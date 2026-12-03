/**
 * Mail relay for the marketplace app. Runs in YOUR Google account (free) and sends mail from your Gmail address.
 * The app calls it over HTTPS, so it works even where outbound SMTP is blocked (Render's free plan).
 *
 * Setup: see README, "Free email". The shared secret is NOT written in this file: put it in
 * Project Settings > Script properties as MAIL_SECRET (same value as MAIL_WEBHOOK_SECRET in Render).
 */
function doPost(e) {
  try {
    var secret = PropertiesService.getScriptProperties().getProperty('MAIL_SECRET');
    var d = JSON.parse(e.postData.contents);
    if (!secret || secret.length < 16 || d.secret !== secret) return out({ ok: false, error: 'forbidden' });
    if (!/^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/.test(String(d.to))) return out({ ok: false, error: 'bad_to' });
    MailApp.sendEmail({
      to: String(d.to),
      subject: String(d.subject).replace(/[\r\n]+/g, ' ').slice(0, 200),
      body: String(d.body).slice(0, 5000),
      name: 'V Score'
    });
    return out({ ok: true });
  } catch (err) {
    return out({ ok: false, error: 'failed' });
  }
}

function out(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
