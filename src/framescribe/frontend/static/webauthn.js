// Passkey ceremonies for setup, login, consent and adding passkeys. No inline script:
// the page's buttons carry data attributes, this file wires them up.
"use strict";

const b64u = {
  toBuf(s) {
    s = s.replace(/-/g, "+").replace(/_/g, "/");
    while (s.length % 4) s += "=";
    return Uint8Array.from(atob(s), (c) => c.charCodeAt(0)).buffer;
  },
  fromBuf(buf) {
    let s = "";
    new Uint8Array(buf).forEach((b) => (s += String.fromCharCode(b)));
    return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  },
};

async function postJSON(url, body) {
  const csrf = document.querySelector('meta[name="csrf"]');
  const resp = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(csrf ? { "X-CSRF-Token": csrf.content } : {}),
    },
    credentials: "same-origin",
    body: JSON.stringify(body || {}),
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(data.error || "request failed (" + resp.status + ")");
  return data;
}

function creationOptions(o) {
  o.challenge = b64u.toBuf(o.challenge);
  o.user.id = b64u.toBuf(o.user.id);
  (o.excludeCredentials || []).forEach((c) => (c.id = b64u.toBuf(c.id)));
  return o;
}

function requestOptions(o) {
  o.challenge = b64u.toBuf(o.challenge);
  (o.allowCredentials || []).forEach((c) => (c.id = b64u.toBuf(c.id)));
  return o;
}

function registrationJSON(cred) {
  return {
    id: cred.id,
    rawId: b64u.fromBuf(cred.rawId),
    type: cred.type,
    response: {
      clientDataJSON: b64u.fromBuf(cred.response.clientDataJSON),
      attestationObject: b64u.fromBuf(cred.response.attestationObject),
      transports: cred.response.getTransports ? cred.response.getTransports() : [],
    },
    clientExtensionResults: cred.getClientExtensionResults(),
  };
}

function assertionJSON(cred) {
  return {
    id: cred.id,
    rawId: b64u.fromBuf(cred.rawId),
    type: cred.type,
    response: {
      clientDataJSON: b64u.fromBuf(cred.response.clientDataJSON),
      authenticatorData: b64u.fromBuf(cred.response.authenticatorData),
      signature: b64u.fromBuf(cred.response.signature),
      userHandle: cred.response.userHandle ? b64u.fromBuf(cred.response.userHandle) : null,
    },
    clientExtensionResults: cred.getClientExtensionResults(),
  };
}

function field(id) {
  const el = document.getElementById(id);
  return el ? el.value : undefined;
}

function report(msg) {
  const el = document.getElementById("status");
  if (el) el.textContent = msg;
}

async function register(btn) {
  const base = btn.dataset.endpoint;
  const extra = { code: field("setup-code"), name: field("passkey-name") };
  const { flow, options } = await postJSON(base + "/options", extra);
  const cred = await navigator.credentials.create({ publicKey: creationOptions(options) });
  const res = await postJSON(base + "/verify", { flow, credential: registrationJSON(cred), ...extra });
  window.location.assign(res.redirect || "/admin");
}

async function authenticate(btn) {
  const base = btn.dataset.endpoint;
  const extra = { request: btn.dataset.request, next: btn.dataset.next };
  const { flow, options } = await postJSON(base + "/options", extra);
  const cred = await navigator.credentials.get({ publicKey: requestOptions(options) });
  const res = await postJSON(base + "/verify", { flow, credential: assertionJSON(cred), ...extra });
  window.location.assign(res.redirect);
}

async function deny(btn) {
  const res = await postJSON(btn.dataset.endpoint, { request: btn.dataset.request });
  window.location.assign(res.redirect);
}

document.addEventListener("DOMContentLoaded", () => {
  const actions = { register, authenticate, deny };
  document.querySelectorAll("[data-action]").forEach((btn) => {
    btn.addEventListener("click", async (ev) => {
      ev.preventDefault();
      btn.disabled = true;
      report("");
      try {
        await actions[btn.dataset.action](btn);
      } catch (err) {
        report(err.message || String(err));
      } finally {
        btn.disabled = false;
      }
    });
  });
});
