// Page behaviour for the admin pages. No inline scripts: the CSP allows 'self' only.
// Every page works without this file; it adds the wizard steps, tabs, copy buttons and the file check.
"use strict";

document.documentElement.classList.add("fs-js");

function all(root, sel) {
  return Array.from(root.querySelectorAll(sel));
}

function initCopy() {
  all(document, "[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const src = document.querySelector(btn.dataset.copy);
      if (!src || !navigator.clipboard) return;
      await navigator.clipboard.writeText(src.textContent.trim());
      const label = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = label), 1500);
    });
  });
}

function initTabs() {
  all(document, "[data-tabs]").forEach((root) => {
    const show = (name) => {
      all(root, "[data-tab]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tab === name)));
      all(root, "[data-panel]").forEach((p) => (p.hidden = p.dataset.panel !== name));
    };
    all(root, "[data-tab]").forEach((b) => b.addEventListener("click", () => show(b.dataset.tab)));
    show(root.querySelector("[data-tab]").dataset.tab);
  });
}

// Reads a Netscape cookies.txt the way the server does and says what it found, before anything is sent.
function inspectCookies(text, authNames, host) {
  const rows = text
    .replace(/\r\n/g, "\n")
    .split("\n")
    .filter((l) => l.trim() && (!l.startsWith("#") || l.startsWith("#HttpOnly_")))
    .map((l) => l.replace(/^#HttpOnly_/, "").split("\t"));
  if (!rows.length || rows.some((r) => r.length < 7)) {
    return [["alert", "This is not a Netscape cookies.txt export."]];
  }
  const out = [];
  const forHost = rows.filter((r) => r[0].replace(/^\./, "").endsWith(host));
  out.push(
    forHost.length
      ? ["ok", `Netscape format, ${forHost.length} cookies for ${host}`]
      : ["alert", `Netscape format, but no cookies for ${host}. Is this the right file?`]
  );
  const auth = forHost.filter((r) => authNames.includes(r[5]));
  if (!auth.length) {
    out.push(["alert", "No login cookie found. Were you signed in when you exported?"]);
    return out;
  }
  out.push(["ok", `Login cookie found: ${auth[0][5]}`]);
  const expiries = auth.map((r) => Number(r[4])).filter((n) => n > 0);
  if (expiries.length) {
    const end = Math.min(...expiries) * 1000;
    const days = Math.floor((end - Date.now()) / 86400000);
    const date = new Date(end).toISOString().slice(0, 10);
    out.push(days < 0 ? ["alert", `Already expired on ${date}`] : ["ok", `Valid until ${date}, ${days} days from now`]);
  }
  return out;
}

function initWizard() {
  const form = document.querySelector("[data-wizard]");
  if (!form) return;
  const steps = all(form, "[data-step]");
  const go = (n) => {
    steps.forEach((s) => (s.hidden = Number(s.dataset.step) !== n));
    all(form, "[data-step-ind]").forEach((li) => {
      const i = Number(li.dataset.stepInd);
      li.dataset.state = i < n ? "done" : i === n ? "current" : "todo";
      if (i === n) li.setAttribute("aria-current", "step");
      else li.removeAttribute("aria-current");
    });
  };
  all(form, "[data-go]").forEach((b) => b.addEventListener("click", () => go(Number(b.dataset.go))));

  const chosen = () => form.querySelector('input[name="platform"]:checked');
  const paint = () => {
    const c = chosen();
    if (!c) return;
    all(form, "[data-platform-name]").forEach((el) => (el.textContent = c.dataset.label));
    all(form, "[data-platform-host]").forEach((el) => (el.textContent = c.dataset.host));
  };
  all(form, 'input[name="platform"]').forEach((r) => r.addEventListener("change", paint));
  paint();

  const drop = form.querySelector("[data-drop]");
  const input = drop.querySelector("input");
  const checks = form.querySelector("[data-checks]");
  const authNames = (form.dataset.authCookies || "").split(",");
  const report = (name, text) => {
    drop.querySelector("[data-drop-title]").textContent = name;
    drop.querySelector("[data-drop-text]").textContent = "Choose another file to replace it.";
    checks.replaceChildren(
      ...inspectCookies(text, authNames, chosen().dataset.host).map(([kind, word]) => {
        const li = document.createElement("li");
        const status = document.createElement("span");
        status.className = `ts-status ts-status--${kind}`;
        const dot = document.createElement("i");
        dot.className = "ts-status__dot";
        dot.setAttribute("aria-hidden", "true");
        status.append(dot, word);
        li.append(status);
        return li;
      })
    );
  };
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (file) report(file.name, await file.text());
  });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, () => drop.setAttribute("data-over", "")));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, () => drop.removeAttribute("data-over")));
  go(Number(form.dataset.start) || 1);
}

document.addEventListener("DOMContentLoaded", () => {
  initCopy();
  initTabs();
  initWizard();
});
