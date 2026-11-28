// BIOS settings for one device: what its firmware exposes to Linux (think-lmi
// on Lenovo ThinkCentres, dell-wmi-sysman, hp-bioscfg), edited here and
// applied by the agent with a "bios-set" command. Changes take effect at the
// device's next reboot.

let h, api, toast;
export function initBios(deps) { ({ h, api, toast } = deps); }

// Settings worth finding without searching, by name, in this order.
const COMMON = [
  /boot.?(order|sequence)/i,
  /power.?loss|after.?power|ac.?(power|recovery|back)|restore.?on.?ac/i,
  /wake.?on.?lan|^wol/i,
  /wake.?up|alarm|auto.?power|power.?on.?(timer|schedule)|rtc/i,
  /^boot.?(mode|priority)$|csm/i,
  /secure.?boot$/i,
  /quick.?boot|fast.?boot/i,
  /network.?boot|pxe/i,
  /usb.?boot/i,
  /num.?lock/i,
];

const commonRank = (a) => {
  if (a.type === "boot-order") return -1;
  const i = COMMON.findIndex((re) => re.test(a.name));
  return i < 0 ? null : i;
};

function bootOrderEditor(attr, onChange) {
  // Enabled devices in boot order, then the rest (not booted from).
  let order = attr.value.split(":").filter(Boolean);
  let off = attr.choices.filter((c) => !order.includes(c));
  const box = h("div", { class: "bios-order" });
  const draw = () => {
    box.replaceChildren(
      ...order.map((x, i) => h("div", { class: "bios-order-item" },
        h("span", { class: "muted small" }, `${i + 1}.`),
        h("span", { class: "mono" }, x),
        h("span", { class: "row", style: "gap:4px;margin-left:auto" },
          h("button", { type: "button", class: "small ghost", disabled: i === 0, title: "Earlier",
            onclick: () => { [order[i - 1], order[i]] = [order[i], order[i - 1]]; changed(); } }, "↑"),
          h("button", { type: "button", class: "small ghost", disabled: i === order.length - 1, title: "Later",
            onclick: () => { [order[i + 1], order[i]] = [order[i], order[i + 1]]; changed(); } }, "↓"),
          h("button", { type: "button", class: "small ghost", disabled: order.length === 1, title: "Don't boot from this",
            onclick: () => { off.push(order.splice(i, 1)[0]); changed(); } }, "✕")))),
      ...off.map((x) => h("div", { class: "bios-order-item off" },
        h("span", { class: "muted small" }, "–"),
        h("span", { class: "mono muted" }, x),
        h("button", { type: "button", class: "small ghost", style: "margin-left:auto", title: "Boot from this, last",
          onclick: () => { off = off.filter((y) => y !== x); order.push(x); changed(); } }, "Add"))));
  };
  const changed = () => { draw(); onChange(order.join(":")); };
  draw();
  return box;
}

function control(attr, onChange) {
  if (attr.type === "boot-order") return bootOrderEditor(attr, onChange);
  if (attr.type === "enumeration" && attr.options?.length) {
    const opts = attr.options.includes(attr.value) ? attr.options : [attr.value, ...attr.options];
    const s = h("select", { onchange: () => onChange(s.value) }, opts.map((o) => h("option", { value: o }, o)));
    s.value = attr.value;
    return s;
  }
  const i = h("input", {
    value: attr.value,
    type: attr.type === "integer" ? "number" : "text",
    min: attr.min_value, max: attr.max_value, step: attr.scalar_increment,
    maxlength: attr.max_length,
    oninput: () => onChange(i.value),
  });
  return i;
}

// The panel. update(dev) is called on every page refresh; it redraws only
// when the device reports different settings and nothing is being edited.
export function biosPanel(dev, { command, deviceId }) {
  const box = h("div");
  let shownHash = null;
  let edits = {};
  let others = null; // other devices of the same model, loaded once

  const dirty = () => Object.keys(edits).length > 0;

  const loadOthers = async (model) => {
    if (others || !model) return others || [];
    try {
      const r = await api("GET", "/api/devices");
      others = r.devices.filter((d) => d.id !== deviceId && d.summary?.hardware?.model === model);
    } catch { others = []; }
    return others;
  };

  const draw = async (bios) => {
    shownHash = bios?.hash || null;
    edits = {};
    const reload = h("button", { type: "button", class: "small", onclick: () => command("bios-read") }, "Read again");
    if (!bios) {
      box.replaceChildren(h("p", { class: "muted small" },
        "This device hasn't reported its BIOS settings. Devices on an OS version with BIOS support send them at their next check-in."),
      reload);
      return;
    }
    const hw = bios.hardware || {};
    const head = h("div", { class: "muted small", style: "margin-bottom:10px" },
      [hw.model, hw.bios_version ? `BIOS ${hw.bios_version}${hw.bios_date ? ` (${hw.bios_date})` : ""}` : ""].filter(Boolean).join(" · "),
      bios.read_at ? ` · read ${new Date(bios.read_at * 1000).toLocaleString()} ` : " ", reload);
    if (!bios.available) {
      box.replaceChildren(head, h("p", { class: "warn small" }, `No BIOS settings available: ${bios.reason || "unknown reason"}.`));
      return;
    }
    const admin = bios.auth?.Admin || {};
    const attrs = bios.attributes || [];
    const notes = h("div");
    if (bios.pending_reboot) notes.append(h("p", { class: "warn small" }, "Changes were saved and take effect when the device reboots."));

    const rows = new Map();
    const row = (a) => {
      const r = h("div", { class: "bios-row" },
        h("div", {}, h("div", { class: "mono" }, a.name),
          a.label ? h("div", { class: "muted small" }, a.label) : ""),
        control(a, (v) => {
          if (v === a.value) delete edits[a.name]; else edits[a.name] = v;
          r.classList.toggle("changed", a.name in edits);
          apply.disabled = !dirty();
          count.textContent = dirty() ? `${Object.keys(edits).length} change(s)` : "";
        }));
      rows.set(a.name, r);
      return r;
    };
    const common = attrs.filter((a) => commonRank(a) !== null)
      .sort((x, y) => commonRank(x) - commonRank(y) || x.name.localeCompare(y.name));
    const rest = attrs.filter((a) => commonRank(a) === null);
    const restBox = h("div", {}, rest.map(row));
    const filter = h("input", { type: "search", placeholder: `Filter ${rest.length} more settings`, style: "width:100%;margin:6px 0",
      oninput: () => {
        const q = filter.value.trim().toLowerCase();
        for (const a of rest) rows.get(a.name).hidden = q && !`${a.name} ${a.label || ""} ${a.value}`.toLowerCase().includes(q);
      } });

    const password = h("input", { type: "password", autocomplete: "off", placeholder: "Supervisor password" });
    const reboot = h("input", { type: "checkbox" });
    const count = h("span", { class: "muted small" });
    const othersBox = h("div");
    const picked = new Set();
    const err = h("div");
    const apply = h("button", { type: "button", class: "primary", disabled: true, onclick: async () => {
      err.replaceChildren();
      if (admin.enabled && !password.value) {
        err.replaceChildren(h("div", { class: "bad small" }, "This device has a BIOS supervisor password: enter it to make changes."));
        return;
      }
      const changes = { ...edits };
      const ids = [deviceId, ...picked];
      const lines = Object.entries(changes).map(([k, v]) => `  ${k}: ${attrs.find((a) => a.name === k)?.value} → ${v}`);
      if (!confirm(`Change ${lines.length} BIOS setting(s) on ${ids.length === 1 ? dev.name : `${ids.length} devices`}?\n\n${lines.join("\n")}\n\n`
        + (reboot.checked ? "The device(s) reboot afterwards." : "They take effect at the next reboot."))) return;
      const args = { changes, reboot: reboot.checked };
      if (password.value) args.password = password.value;
      try {
        if (ids.length === 1) await command("bios-set", args);
        else {
          await api("POST", "/api/devices/bulk", { ids, command: "bios-set", args });
          toast(`BIOS changes queued on ${ids.length} devices`);
        }
        password.value = "";
        apply.disabled = true;
        count.textContent = "Sent; the result shows under Commands.";
        edits = {};
        for (const r of rows.values()) r.classList.remove("changed");
      } catch (e) { err.replaceChildren(h("div", { class: "bad small" }, e.message)); }
    } }, "Apply");

    loadOthers(hw.model).then((list) => {
      if (!list.length) return;
      othersBox.replaceChildren(h("details", {},
        h("summary", { class: "small" }, `Also apply to other ${hw.model} devices (${list.length})`),
        h("p", { class: "muted small" }, "The same changes, with the same password. A device that lacks one of these settings or values changes nothing and reports why."),
        list.map((d) => h("label", { class: "check small", style: "display:flex" },
          h("input", { type: "checkbox", onchange: (e) => e.target.checked ? picked.add(d.id) : picked.delete(d.id) }),
          h("span", { class: `dot ${d.online ? "on" : "off"}` }), d.name))));
    });

    box.replaceChildren(head, notes,
      common.length ? h("div", {}, common.map(row)) : "",
      rest.length ? h("details", { open: !common.length }, h("summary", { class: "small", style: "margin-top:8px" }, common.length ? `More settings (${rest.length})` : `Settings (${rest.length})`),
        filter, restBox) : "",
      h("div", { class: "bios-apply" },
        admin.enabled ? h("label", { class: "field" }, h("span", {}, "BIOS supervisor password (set on this device; used once, not stored)"), password)
          : h("p", { class: "muted small" }, "No BIOS supervisor password is set on this device."),
        othersBox,
        h("label", { class: "check small" }, reboot, "Reboot after applying"),
        err,
        h("div", { class: "row" }, apply, count)));
  };

  box.update = (d) => {
    dev = d;
    const hash = d.bios?.hash || null;
    if (hash === shownHash && box.firstChild) return;
    if (dirty()) {
      if (!box.querySelector(".bios-stale")) {
        box.prepend(h("p", { class: "warn small bios-stale" }, "The device reported new BIOS values. ",
          h("button", { type: "button", class: "small", onclick: () => draw(dev.bios) }, "Discard my edits and show them")));
      }
      return;
    }
    draw(d.bios);
  };
  box.update(dev);
  return box;
}
