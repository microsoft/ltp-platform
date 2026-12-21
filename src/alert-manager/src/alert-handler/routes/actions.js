// Copyright (c) Microsoft Corporation
// All rights reserved.
//
// MIT License
//
// Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
// documentation files (the "Software"), to deal in the Software without restriction, including without limitation
// the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
// to permit persons to whom the Software is furnished to do so, subject to the following conditions:
// The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED *AS IS*, WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING
// BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
// NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
// DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

const express = require('express');
const emailController = require('@alert-handler/controllers/mail');
const jobController = require('@alert-handler/controllers/job');
const nodeController = require('@alert-handler/controllers/node');
const userController = require('@alert-handler/controllers/user');
const logController = require('@alert-handler/controllers/log');
const { isTemplateName } = require('@alert-handler/models/mail');

const router = express.Router();

// Alertmanager delivers JSON to localhost in the same pod, never via a browser.
const localPeers = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1']);
router.use('/alert-handler', (req, res, next) => {
  if (
    !localPeers.has(req.socket.remoteAddress) ||
    req.get('Origin') !== undefined ||
    req.get('Sec-Fetch-Site') !== undefined
  ) {
    return res.sendStatus(403);
  }
  if (!req.is('application/json')) {
    return res.sendStatus(415);
  }
  if (req.query.template !== undefined && !isTemplateName(req.query.template)) {
    return res.sendStatus(400);
  }
  return next();
});

// email
router
  .route('/alert-handler/send-email-to-admin')
  /** POST /alert-handler/send-email-to-admin */
  .post(emailController.sendEmailToAdmin);

router
  .route('/alert-handler/send-email-to-group')
  /** POST /alert-handler/send-email-to-admin */
  .post(emailController.sendEmailToGroup);

router
  .route('/alert-handler/send-email-to-user')
  /** POST /alert-handler/send-email-to-user */
  .post(emailController.sendEmailToUser);

// job
router
  .route('/alert-handler/stop-jobs')
  /** POST /alert-handler/stop-jobs */
  .post(jobController.stopJobs);

router
  .route('/alert-handler/tag-jobs/:tag')
  /** POST /alert-handler/tag-jobs/:tag */
  .post(jobController.tagJobs);

// node
router
  .route('/alert-handler/cordon-nodes')
  /** POST /alert-handler/cordon-nodes */
  .post(nodeController.cordonNodes);

router
  .route('/alert-handler/uncordon-nodes')
  /** POST /alert-handler/uncordon-nodes */
  .post(nodeController.uncordonNodes);

router
  .route('/alert-handler/drain-nodes')
  /** POST /alert-handler/drain-nodes */
  .post(nodeController.drainNodes);

router
  .route('/alert-handler/reboot-nodes')
  /** POST /alert-handler/reboot-nodes */
  .post(nodeController.rebootNodes);

router
  .route('/alert-handler/fix-nvidia-gpu-low-perf')
  /** POST /alert-handler/fix-nvidia-gpu-low-perf */
  .post(nodeController.fixNvidiaGPULowPerf);

router
  .route('/alert-handler/set-quotas')
  /** POST /alert-handler/set-quota */
  .post(userController.setQuotas);

// log
router
  .route('/alert-handler/log-alerts')
  /** POST /alert-handler/log-alerts */
  .post(logController.logAlerts);

module.exports = router;
