#/bin/bash

docker run --rm -v {{ base_dir_repo }}:/repo -v {{ playbook_dir }}/.output:/output \
  -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory -e GIT_CONFIG_VALUE_0=/repo \
  golang:1.26.12 /bin/bash -c "cd /repo && make build && cp bin/virtual-kubelet /output"