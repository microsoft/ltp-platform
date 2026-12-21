// Copyright (c) Microsoft Corporation
// All rights reserved.

const axios = require('axios');
const logger = require('@alert-handler/common/logger');
const path = require('path');
const { escapeXML } = require('ejs');

let _email = null;

function getEmailClient() {
  if (!_email) {
    const nodemailer = require('nodemailer');
    const Email = require('email-templates');
    const transporter = nodemailer.createTransport({
      host: process.env.EMAIL_CONFIGS_SMTP_HOST,
      port: parseInt(process.env.EMAIL_CONFIGS_SMTP_PORT),
      secure: false,
      auth: {
        user: process.env.EMAIL_CONFIGS_SMTP_AUTH_USERNAME,
        pass: process.env.EMAIL_CONFIGS_SMTP_AUTH_PASSWORD,
      },
    });
    _email = new Email({
      message: {
        from: process.env.EMAIL_CONFIGS_SMTP_FROM,
      },
      send: true,
      preview: false,
      transport: transporter,
      views: {
        options: {
          extension: 'ejs',
        },
      },
    });
  }
  return _email;
}

// OpenPAI handbook troubleshooting
const troubleshootingURL =
  'https://openpai.readthedocs.io/en/latest/manual/cluster-admin/troubleshooting.html';

// ConfigMap templates are single directory names, including custom templates.
const isTemplateName = (name) =>
  typeof name === 'string' && /^[a-zA-Z0-9_-][a-zA-Z0-9_.-]*$/.test(name);

// Rebuild only the literal formatting tokens and inline PNGs produced by the report.
function renderReport(description) {
  if (typeof description !== 'string') return '';
  const token = /<\/?(?:h[1-6]|p|strong|em|ul|ol|li|blockquote|pre|code|table|thead|tbody|tr|th|td)>|<(?:br|hr) ?\/?>|<img alt="([^"<>]*)" src="data:image\/png;base64,([A-Za-z0-9+/]+=*)" ?\/?>|&(?:amp|lt|gt|quot|#39);/g;
  const parts = [];
  let offset = 0;
  for (const match of description.matchAll(token)) {
    parts.push(escapeXML(description.slice(offset, match.index)));
    parts.push(match[2]
      ? `<img alt="${escapeXML(match[1])}" src="data:image/png;base64,${match[2]}" />`
      : match[0]);
    offset = match.index + match[0].length;
  }
  parts.push(escapeXML(description.slice(offset)));
  return parts.join('');
}

const sendEmail = async (template, receiver, alerts, req) => {
  if (!isTemplateName(template)) {
    throw new Error('Invalid mail template name');
  }
  try {
    await getEmailClient().send({
      template: path.join('/etc/alerthandler/templates/', template),
      message: {
        to: receiver,
      },
      locals: {
        renderReport,
        cluster_id: process.env.CLUSTER_ID,
        alerts: alerts,
        groupLabels: req.body.groupLabels,
        externalURL: req.body.externalURL,
        webportalURL: process.env.WEBPORTAL_URI,
        troubleshootingURL: troubleshootingURL,
      },
    });
    logger.info(`alert-handler successfully send email to ${receiver}`);
  } catch (error) {
    logger.error(`alert-handler failed to send email to ${receiver}`, error);
    throw error;
  }
};

const sendEmailToUsers = async (alerts, template, req) => {
  // group alerts by username
  const alertsGrouped = {};
  alerts.map((alert, index) => {
    const userName = alert.labels.username;
    if (userName in alertsGrouped) {
      alertsGrouped[userName].push(alerts[index]);
    } else {
      alertsGrouped[userName] = [alerts[index]];
    }
  });

  if (alertsGrouped) {
    // send emails to different users separately
    try {
      await Promise.all(
        Object.keys(alertsGrouped).map(async (username) => {
          const userEmail = await getUserEmail(username, req.token);
          if (userEmail) {
            sendEmail(template, userEmail, alertsGrouped[username], req);
          } else {
            logger.info(`User ${username} has no email configured`);
          }
        }),
      );
      logger.info('alert-handler successfully send emails to users');
    } catch (error) {
      logger.error('alert-handler failed to send email to users', error);
      throw error;
    }
  }
};

const getUserEmail = async (username, token) => {
  return axios
    .get(`${process.env.REST_SERVER_URI}/api/v2/users/${username}`, {
      headers: {
        Authorization: `Bearer ${token}`,
        'Content-Type': 'application/json',
      },
    })
    .then((response) => {
      return response.data.email;
    });
};

// module exports
module.exports = {
  isTemplateName,
  sendEmail,
  getUserEmail,
  sendEmailToUsers,
};
