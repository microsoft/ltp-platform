#!/usr/bin/env python3

# Copyright (c) Microsoft Corporation.
# Licensed under the MIT license.


import os
import re
import http.server
import ipaddress
import json
import logging
import shlex
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from kubernetes import client, config

from ltp_storage.factory import create_node_status_client, create_node_action_client
from ltp_storage.data_schema.node_status import NodeStatus

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)
logger.setLevel(logging.DEBUG)


class ClusterLocalStorageService(http.server.ThreadingHTTPServer):
    """Cluster-local Storage Service."""
    @staticmethod
    def request_limit():
        name = "CLUSTER_LOCAL_STORAGE_MAX_REQUEST_BYTES"
        value = os.getenv(name, "1048576")
        if not re.fullmatch(r"[0-9]{1,19}", value) or not 0 < int(value) <= 2**63 - 1:
            raise ValueError(f"{name} must be a positive 64-bit integer")
        return int(value)

    def __init__(self, bind, storage_root="/", sync_interval=600):
        self.max_request_bytes = self.request_limit()
        self.root = Path(os.getenv("CLUSTER_LOCAL_STORAGE_ROOT", storage_root)).resolve()
        self.cluster = os.getenv("CLUSTER_LOCAL_STORAGE_CLUSTER", "")
        self.cluster_hostname_regex = re.compile(os.getenv("CLUSTER_LOCAL_STORAGE_CLUSTER_HOSTNAME_REGEX", ""), flags=re.IGNORECASE)

        self.lock = threading.Lock()
        self.state = "idle"
        self.sync_interval = int(os.getenv("CLUSTER_LOCAL_STORAGE_SYNC_INTERVAL", sync_interval))

        self.status_client = create_node_status_client() if os.getenv("LTP_STORAGE_BACKEND_DEFAULT") else None
        self.action_client = create_node_action_client() if os.getenv("LTP_STORAGE_BACKEND_DEFAULT") else None

        try:
            config.load_incluster_config()
        except config.config_exception.ConfigException:
            try:
                config.load_kube_config()
            except config.config_exception.ConfigException as e:
                raise RuntimeError("Could not find any Kubernetes credentials") from e
        self.k8s = client.CoreV1Api()

        self._hostfile = "/tmp/hostfile"
        self._bin_dir = os.getenv("CLUSTER_LOCAL_STORAGE_BIN", "/usr/local/cluster-local-storage").rstrip("/")
        self._commands = {
            "size": f"\"find {self.root}" + " -type f -print0 | du -cb --files0-from=- | awk '/total/{print $1}'\"",
            "sync": f"{self._bin_dir}/datasync.sh {self.root} " + "{src} {dst}",
        }

        self._max_workers = int(os.getenv("CLUSTER_LOCAL_STORAGE_MAX_WORKERS", 64))
        self._shutdown_evt = threading.Event()

        super().__init__(bind, self._handler_factory())
        self._sync_thread = threading.Thread(
            target=self._sync_loop,
            name="sync-loop",
        )
        self._sync_thread.start()

        logger.info(f"Serving {self.root} for {self.cluster} cluster on http://{bind[0]}:{bind[1]}")

    def _safe_path(self, rel):
        # bcast.sh passes the path to further parallel SSH shells.
        if not isinstance(rel, str) or not re.fullmatch(r"[\w./@+=,-]+", rel) or ".." in Path(rel).parts:
            raise ValueError("Invalid storage path")
        p = (self.root / rel).resolve()
        if p == self.root or self.root == Path("/") or not re.fullmatch(r"[\w./@+=,-]+", str(p)):
            raise ValueError("Invalid storage path")
        try:
            p.relative_to(self.root)
        except ValueError:
            raise ValueError(f"Illegal path {rel}") from None
        return str(p)

    @staticmethod
    def _blob_source(blob_dir, blob_token):
        if not all(isinstance(value, str) and value.strip() and not re.search(r"[\x00-\x1f\x7f]", value)
                   for value in (blob_dir, blob_token)):
            raise ValueError("Invalid blob parameters")
        url = urllib.parse.urlsplit(blob_dir)
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or "?" in blob_dir or "#" in blob_dir or "\\" in blob_dir
                or url.port == 0 or url.netloc.endswith(":") or "%" in url.netloc
                or any(c.isspace() for c in url.netloc) or not blob_token.lstrip("?").strip()):
            raise ValueError("Invalid blob URL")
        host = url.hostname.rstrip(".")
        if not host or host == "localhost" or host.endswith(".localhost"):
            raise ValueError("Invalid blob host")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            pass  # DNS names are resolved on the worker running AzCopy.
        else:
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            if address.is_loopback or address.is_link_local or address.is_unspecified or address.is_multicast:
                raise ValueError("Invalid blob host")
        return f"{blob_dir}?{blob_token.lstrip('?')}"

    def _set_state(self, new):
        logger.debug(f"===== State {self.state} -> {new} =====")
        self.state = new

    def _get_node(self, data=True, num=None, write_file=False):
        status = NodeStatus.AVAILABLE if data else NodeStatus.AVAILABLE_NODATA
        hostnames = [n.HostName for n in self.status_client.get_nodes_by_status(status.value)] if self.status_client else []
        hostnames = list(filter(self.cluster_hostname_regex.search, hostnames))
        if not all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", node) for node in hostnames):
            raise ValueError("Invalid node name")
        logger.debug(f"Queried {len(hostnames)} {status.value} nodes: {','.join(hostnames)}")
        if write_file:
            with open(self._hostfile, "w") as f:
                f.write("\n".join(hostnames) + "\n")
        if num and len(hostnames) < num:
            raise RuntimeError(f"Cannot find {num} {status.value} nodes")
        return hostnames[:num] if num else hostnames

    def _update_node_status(self, hostname, data=True, reason=""):
        status = NodeStatus.AVAILABLE if data else NodeStatus.AVAILABLE_NODATA
        prev = NodeStatus.AVAILABLE_NODATA if data else NodeStatus.AVAILABLE
        # cordon or uncordon nodes
        self.k8s.patch_node(
            name=hostname,
            body={"spec": {"unschedulable": (not data)}},
        )
        if self.action_client:
            self.action_client.update_node_action(
                hostname,
                f"{prev.value}-{status.value}",
                time.time(), reason, "", "",
            )
        if self.status_client:
            self.status_client.update_node_status(
                hostname,
                status.value,
                time.time(),
            )

    def _ensure_cordon(self):
        nodes = self._get_node(data=False)
        if len(nodes) == 0:
            logger.info("Skip cordon due to no available_nodata node")
            return
        logger.info(f"Cordoning {len(nodes)} nodes in available_nodata status ...")
        try:
            for hostname in nodes:
                self.k8s.patch_node(
                    name=hostname,
                    body={"spec": {"unschedulable": True}},
                )
        except Exception as e:
            logger.error(f"Cordon failed due to {e}")
            return
        logger.info("Cordon done")

    def _download_from_blob(self, rel, blob_dir, blob_token):
        path = self._safe_path(rel)
        source = self._blob_source(blob_dir, blob_token)
        with self.lock:
            self._set_state("downloading")
            logger.info("Downloading %s", path)
            try:
                node = self._get_node(data=True, num=1, write_file=True)[0]
                azcopy = shlex.join(["azcopy", "sync", "--output-level", "essential",
                                     "--log-level", "WARNING", "--recursive", source, path])
                # Keep the SAS out of local argv, logs and process errors.
                subprocess.run(["ssh", "--", node, "sh -s"], input=azcopy, text=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                subprocess.run(["scp", "--", self._hostfile, f"{node}:{self._hostfile}"], check=True)
                broadcast = shlex.join([f"{self._bin_dir}/bcast.sh", "-h", self._hostfile, "-p", path])
                subprocess.run(["ssh", "--", node, broadcast], check=True)
                logger.info(f"Broadcast {path} finished on {node}")
                return True
            finally:
                self._set_state("idle")

    def _delete(self, rel):
        path = self._safe_path(rel)
        with self.lock:
            self._set_state("deleting")
            logger.info(f"Deleting {path} ...")
            try:
                nodes = self._get_node(data=True)
                results = []
                with ThreadPoolExecutor(max_workers=self._max_workers) as executor:
                    for node in nodes:
                        cmd = ["ssh", "--", node, shlex.join(["rm", "-rf", "--", path])]
                        results.append((node, executor.submit(subprocess.run, cmd)))
                failed = []
                for node, res in results:
                    r = res.result()
                    if r.returncode != 0:
                        failed.append(node)
                        self._update_node_status(node, data=False, reason="Deletion failed")
                if failed:
                    logger.warning(f"Delete failed on: {' '.join(failed)}")
                logger.info(f"Delete {path} finished")
                return len(failed) == 0
            except Exception as e:
                logger.error(f"Delete failed due to: {e}")
                raise
            finally:
                self._set_state("idle")

    def _size(self):
        with self.lock:
            logger.info("Checking size ...")
            cmd = f"ssh {self._get_node(data=True, num=1)[0]} {self._commands['size']}"
            logger.debug(f"Execute command: {cmd}")
            try:
                result = subprocess.run(
                    cmd,
                    shell=True,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                size = result.stdout.strip().split()[0]
                logger.info(f"Size {size} bytes")
                return size
            except Exception as e:
                logger.error(f"Check size failed due to: {e}")
                if isinstance(e, subprocess.CalledProcessError):
                    logger.error(f"\n[stdout]\n{e.stdout}[stderr]\n{e.stderr}")
                raise

    def _filter(self):
        srcs = self._get_node(data=True)
        if len(srcs) == 0:
            logger.info("Skip filter due to no available node")
            return
        logger.info(f"Filter available_nodata nodes from {len(srcs)} available nodes")
        results = []
        with ThreadPoolExecutor(max_workers=self._max_workers) as executor:
            for src in srcs:
                cmd = f"ssh {src} {self._commands['size']}"
                logger.debug(f"Execute command: {cmd}")
                results.append(executor.submit(subprocess.run, cmd, shell=True, capture_output=True, text=True))
        sizes = {}
        for res in results:
            r = res.result()
            node = r.args.split(" ")[1]
            if r.returncode != 0:
                sizes[node] = -1
            else:
                sizes[node] = r.stdout.strip().split()[0]
        counter = Counter(s for s in sizes.values() if int(s) > 0)
        if len(counter) == 0:
            logger.info("All available nodes have 0 files")
        else:
            ref_size, freq = max(counter.items(), key=lambda item: (item[1], item[0]))
            filtered = [node for node, s in sizes.items() if s != ref_size]
            logger.info(f"Filtered {len(filtered)} nodes from {len(srcs)} nodes, where {freq} nodes have {ref_size} bytes.")
            for node in filtered:
                self._update_node_status(node, data=False, reason="Node in available state but missing data")
        logger.info("Filtered finished")

    def _sync(self):
        dsts = self._get_node(data=False)
        srcs = self._get_node(data=True)
        if len(dsts) == 0 or len(srcs) == 0:
            logger.info(f"Skip sync due to no {'available_nodata' if len(dsts) == 0 else 'available'} node")
            return
        logger.info(f"Get {len(dsts)} available_nodata nodes and {len(srcs)} available nodes")
        results = []
        with ThreadPoolExecutor(max_workers=self._max_workers) as executor:
            # leave the extra dsts to next time if len(dsts) > len(srcs)
            for src, dst in zip(srcs, dsts):
                cmd = f"ssh {src} {self._commands['sync'].format(src=src, dst=dst)}"
                logger.debug(f"Execute command: {cmd}")
                results.append(executor.submit(subprocess.run, cmd, shell=True))
        failed = []
        for res in results:
            r = res.result()
            node = r.args.split(" ")[-1]
            if r.returncode != 0:
                failed.append(node)
            else:
                self._update_node_status(node, data=True, reason=f"Data synced from {r.args.split(' ')[-2]}")
        if failed:
            logger.warning(f"Sync failed on: {' '.join(failed)}")
        logger.info("Sync finished")

    def _sync_loop(self):
        while not self._shutdown_evt.is_set():
            time.sleep(self.sync_interval)
            # avaialable_nodata nodes may be scheduable
            self._ensure_cordon()
            # skip if someone else owns the lock
            if not self.lock.acquire(blocking=False):
                continue
            self._set_state("sync")
            logger.info("Running sync loop ...")
            try:
                self._filter()
                self._sync()
            except Exception as e:
                logger.error(f"Sync loop failed due to {e}")
            finally:
                self._set_state("idle")
                self.lock.release()

    def _handler_factory(self):
        service = self

        class H(http.server.BaseHTTPRequestHandler):
            def _parse(self):
                # The portal sends same-origin JSON through Pylon. These browser
                # checks do not establish the identity of non-browser clients.
                site = self.headers.get("Sec-Fetch-Site")
                if site is not None and site != "same-origin":
                    self.send_error(403)
                    return None
                if ((site is not None or "Origin" in self.headers)
                        and self.headers.get_content_type() != "application/json"):
                    self.send_error(415)
                    return None
                try:
                    lengths = self.headers.get_all("Content-Length", [])
                    if (len(lengths) != 1 or "Transfer-Encoding" in self.headers
                            or not re.fullmatch(r"[0-9]+", lengths[0])):
                        raise ValueError
                    length = int(lengths[0])
                    if length > service.max_request_bytes:
                        self.send_error(413)
                        return None
                    raw = self.rfile.read(length)
                    if len(raw) != length:
                        raise ValueError
                    data = json.loads(raw.decode("utf-8"))
                    if not isinstance(data, dict):
                        raise ValueError
                    service._safe_path(data.get("path"))
                    if self.command == "POST":
                        service._blob_source(data.get("blob_dir"), data.get("blob_token"))
                    return data
                except (ValueError, RecursionError, OSError):
                    self.send_error(400, "Invalid storage request")
                    return None

            def _json(self, code, obj):
                payload = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            # POST /storage
            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/storage":
                    self.send_error(404)
                    return

                data = self._parse()
                if data is None:
                    return

                try:
                    out = service._download_from_blob(
                        data.get("path"),
                        data.get("blob_dir"),
                        data.get("blob_token"),
                    )
                except Exception:
                    logger.error("Download failed")
                    try:
                        service._delete(data.get("path"))
                    except Exception:
                        logger.error("Download cleanup failed")
                    self._json(500, {"error": "Download failed"})
                    return
                self._json(200, {"success": out})

            # DELETE /storage
            def do_DELETE(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/storage":
                    self.send_error(404)
                    return
                data = self._parse()
                if data is None:
                    return

                try:
                    out = service._delete(data.get("path"))
                    self._json(200, {"success": out})
                except Exception:
                    logger.error("Delete failed")
                    self._json(500, {"error": "Delete failed"})

            # GET /healthz, /status, /size
            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path in ("/healthz", "/health"):
                    self._json(200, {"status": "ok"})
                    return

                if parsed.path == "/status":
                    state = service.state
                    if state == "idle" and service.lock.locked():
                        state = "busy"
                    self._json(200, {"status": state})
                    return

                if parsed.path == "/size":
                    if service.state == "idle" and not service.lock.locked():
                        try:
                            out = service._size()
                            self._json(200, {"size": out})
                        except Exception as e:
                            logger.exception("Check size failed")
                            self._json(500, {"error": str(e)})
                    else:
                        self.send_error(423, "locked")
                    return

                self.send_error(404)

            # (optional) quieter log
            def log_message(self, fmt, *args):
                logger.info("%s - %s", self.client_address[0], fmt % args)

        return H

    def shutdown(self):
        """Override shutdown to stop the sync thread first."""
        logger.info("Shutdown initiated ...")
        self._shutdown_evt.set()
        # stops _sync_loop()
        self._sync_thread.join()
        logger.info("Shutdown complete")

    @classmethod
    def run(cls, host="0.0.0.0", port=7000):
        server = cls((host, int(os.getenv("CLUSTER_LOCAL_STORAGE_PORT", port))))

        try:
            server.serve_forever()
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    ClusterLocalStorageService.run()
