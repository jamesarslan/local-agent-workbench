// Right-hand Factory inspector: edits selected node config, edge loop flags, or factory settings & validation issues.
(function () {
  "use strict";
  const AW = (window.AW = window.AW || {});
  const el = AW.el;
  const ui = AW.ui;
  const fm = AW.factoryModel;

  function whenMatches(spec, config) {
    if (!spec || !spec.when) return true;
    for (const [k, v] of Object.entries(spec.when)) {
      if ((config || {})[k] !== v) return false;
    }
    return true;
  }

  AW.factoryInspector = function ({ catalog, accounts, onUpdate, onFocusNode, onDeleteNode, onDeleteEdge }) {
    const typesById = new Map((catalog && catalog.node_types ? catalog.node_types : []).map((t) => [t.type, t]));
    const root = el("aside", { class: "fxc-inspector", attrs: { "aria-label": "Factory inspector" } });
    let currentDefn = null;
    let currentSelection = { kind: "factory", id: null };
    let currentIssues = [];
    let accountList = Array.isArray(accounts) ? accounts : [];

    function renderField(key, spec, config, onFieldChange) {
      if (!whenMatches(spec, config)) return null;
      const val = config[key] !== undefined ? config[key] : spec.default;

      if (spec.kind === "bool") {
        const t = ui.toggle(spec.label, {
          description: spec.help,
          checked: Boolean(val),
          onChange: (checked) => onFieldChange(key, checked),
        });
        return t.el;
      }

      if (spec.kind === "choice") {
        const sel = el("select");
        for (const c of spec.choices || []) {
          sel.append(el("option", { value: c, text: c }));
        }
        sel.value = String(val ?? "");
        sel.addEventListener("change", () => onFieldChange(key, sel.value));
        return ui.field(spec.label, sel, { hint: spec.help }).el;
      }

      if (spec.kind === "account") {
        const wantedService =
          spec.service || (spec.service_from && spec.services ? spec.services[config[spec.service_from]] : null);
        const matching = accountList.filter((a) => !wantedService || a.service === wantedService);
        const sel = el("select");
        sel.append(el("option", { value: "", text: matching.length ? "Choose saved account…" : "No matching account in Settings → Plugins" }));
        for (const a of matching) sel.append(el("option", { value: a.id, text: a.name + " (" + a.service + ")" }));
        if (val && !matching.some((a) => a.id === val)) sel.append(el("option", { value: val, text: val + " (custom)" }));
        sel.value = String(val ?? "");
        sel.addEventListener("change", () => onFieldChange(key, sel.value));
        const wrap = ui.field(spec.label, sel, { hint: spec.help }).el;
        wrap.append(
          ui.button("Open Settings → Plugins", {
            kind: "link",
            onClick: () => AW.advanced.open("Plugins"),
          }),
        );
        return wrap;
      }

      if (spec.kind === "int") {
        const inp = el("input", {
          type: "number",
          value: String(val ?? spec.default ?? 0),
          attrs: { min: spec.min, max: spec.max },
        });
        inp.addEventListener("change", () => {
          const n = parseInt(inp.value, 10);
          if (Number.isFinite(n)) onFieldChange(key, n);
        });
        return ui.field(spec.label, inp, { hint: spec.help }).el;
      }

      if (spec.kind === "textarea") {
        const ta = el("textarea", { value: String(val ?? ""), attrs: { rows: 4 } });
        ta.addEventListener("change", () => onFieldChange(key, ta.value));
        return ui.field(spec.label, ta, { hint: spec.help }).el;
      }

      if (spec.kind === "list" || spec.kind === "argv") {
        const arr = Array.isArray(val) ? val : [];
        const ta = el("textarea", {
          class: "mono",
          value: arr.join("\n"),
          attrs: { rows: 3, placeholder: spec.kind === "argv" ? "One argument per line (e.g. python\n-m\nunittest)" : "One entry per line" },
        });
        ta.addEventListener("change", () => {
          const items = ta.value
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean);
          onFieldChange(key, items);
        });
        return ui.field(spec.label, ta, { hint: spec.help }).el;
      }

      if (spec.kind === "members") {
        const members = Array.isArray(val) ? fm.clone(val) : [];
        const host = el("div", { class: "fx-stack" });
        const head = el("div", { class: "fxc-insp-head" }, el("strong", { text: spec.label + " (" + members.length + ")" }));
        head.append(
          ui.button("Add reviewer", {
            small: true,
            onClick() {
              members.push({ role: "Reviewer " + (members.length + 1), harness: "omp", prompt: "Review the diff and vote pass or fail.", mock: {} });
              onFieldChange(key, members);
            },
          }),
        );
        host.append(head);
        members.forEach((m, idx) => {
          const roleIn = el("input", { type: "text", value: m.role || "", attrs: { placeholder: "Role" } });
          roleIn.addEventListener("change", () => {
            members[idx].role = roleIn.value.trim();
            onFieldChange(key, members);
          });
          const harSel = el("select");
          for (const h of (spec.item && spec.item.harness && spec.item.harness.choices) || ["omp", "claude", "codex", "opencode", "pi", "mock"]) {
            harSel.append(el("option", { value: h, text: h }));
          }
          harSel.value = m.harness || "omp";
          harSel.addEventListener("change", () => {
            members[idx].harness = harSel.value;
            onFieldChange(key, members);
          });
          const prTa = el("textarea", { value: m.prompt || "", attrs: { rows: 2 } });
          prTa.addEventListener("change", () => {
            members[idx].prompt = prTa.value;
            onFieldChange(key, members);
          });
          const rmBtn = ui.button("Remove", {
            small: true,
            kind: "danger",
            onClick() {
              if (members.length <= 1) return;
              members.splice(idx, 1);
              onFieldChange(key, members);
            },
          });
          host.append(
            el(
              "div",
              { class: "fxc-member" },
              ui.field("Role", roleIn).el,
              ui.field("Agent", harSel).el,
              ui.field("Instructions", prTa).el,
              members.length > 1 ? rmBtn : null,
            ),
          );
        });
        return host;
      }

      if (spec.kind === "json") {
        const ta = el("textarea", { class: "mono", value: JSON.stringify(val || {}, null, 2), attrs: { rows: 3 } });
        const f = ui.field(spec.label, ta, { hint: spec.help });
        ta.addEventListener("change", () => {
          try {
            const parsed = JSON.parse(ta.value || "{}");
            f.setError("");
            onFieldChange(key, parsed);
          } catch {
            f.setError("Enter valid JSON.");
          }
        });
        return f.el;
      }

      const inp = el("input", {
        type: "text",
        class: spec.kind === "path" || spec.kind === "glob" || spec.kind === "branch" ? "mono" : "",
        value: String(val ?? ""),
      });
      inp.addEventListener("change", () => onFieldChange(key, inp.value.trim()));
      return ui.field(spec.label, inp, { hint: spec.help }).el;
    }

    function renderIssues(list) {
      if (!list.length) return null;
      const box = el("div", { class: "fxc-issues" });
      for (const issue of list) {
        const btn = el("button", {
          type: "button",
          class: "fxc-issue " + (issue.level === "error" ? "error" : "warning"),
          text: (issue.level === "error" ? "Error: " : "Warning: ") + issue.message,
          on: {
            click() {
              if (issue.node && onFocusNode) onFocusNode(issue.node);
            },
          },
        });
        box.append(btn);
      }
      return box;
    }

    function paint() {
      root.replaceChildren();
      if (!currentDefn) {
        root.append(ui.empty("Select a factory to edit."));
        return;
      }

      if (currentSelection.kind === "node" && currentSelection.id) {
        const node = (currentDefn.nodes || []).find((n) => n.id === currentSelection.id);
        if (node) {
          const spec = typesById.get(node.type) || { label: node.type, summary: "", config: {} };
          const head = el(
            "div",
            { class: "fxc-insp-head" },
            el("h3", { class: "fxc-insp-title", text: spec.label }),
            ui.button("Delete", { small: true, kind: "danger", onClick: () => onDeleteNode && onDeleteNode(node.id) }),
          );
          root.append(head);
          if (spec.summary) root.append(el("p", { class: "hint", text: spec.summary }));

          const nodeIssues = currentIssues.filter((i) => i.node === node.id);
          const issuesEl = renderIssues(nodeIssues);
          if (issuesEl) root.append(issuesEl);

          const nameIn = el("input", { type: "text", value: node.name || "" });
          nameIn.addEventListener("change", () => {
            const next = fm.clone(currentDefn);
            const target = next.nodes.find((n) => n.id === node.id);
            if (target) target.name = nameIn.value.trim() || spec.label;
            onUpdate && onUpdate(next);
          });
          root.append(ui.field("Step label", nameIn).el);

          for (const [key, fieldSpec] of Object.entries(spec.config || {})) {
            const fieldEl = renderField(key, fieldSpec, node.config || {}, (k, v) => {
              const next = fm.clone(currentDefn);
              const target = next.nodes.find((n) => n.id === node.id);
              if (target) {
                target.config = target.config || {};
                target.config[k] = v;
              }
              onUpdate && onUpdate(next);
            });
            if (fieldEl) root.append(fieldEl);
          }
          return;
        }
      }

      if (currentSelection.kind === "edge" && currentSelection.id) {
        const edge = (currentDefn.edges || []).find((e) => e.id === currentSelection.id);
        if (edge) {
          root.append(
            el(
              "div",
              { class: "fxc-insp-head" },
              el("h3", { class: "fxc-insp-title", text: "Connection" }),
              ui.button("Delete", { small: true, kind: "danger", onClick: () => onDeleteEdge && onDeleteEdge(edge.id) }),
            ),
            el("p", { class: "hint mono", text: edge.from + "." + edge.from_port + " → " + edge.to + "." + edge.to_port }),
            ui.toggle("Loop connection", {
              description: "Allows this connection to cycle back up to the factory's loop limit.",
              checked: Boolean(edge.loop),
              onChange(on) {
                const next = fm.clone(currentDefn);
                const target = next.edges.find((e) => e.id === edge.id);
                if (target) target.loop = on;
                onUpdate && onUpdate(next);
              },
            }).el,
          );
          return;
        }
      }

      // Factory-level properties
      root.append(el("div", { class: "fxc-insp-head" }, el("h3", { class: "fxc-insp-title", text: "Factory settings" })));
      const issuesEl = renderIssues(currentIssues);
      if (issuesEl) root.append(issuesEl);

      const nameIn = el("input", { type: "text", value: currentDefn.name || "" });
      nameIn.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.name = nameIn.value.trim() || "Factory";
        onUpdate && onUpdate(next);
      });
      const idIn = el("input", { type: "text", class: "mono", value: currentDefn.id || "" });
      idIn.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.id = fm.slugId(idIn.value);
        onUpdate && onUpdate(next);
      });
      const descTa = el("textarea", { value: currentDefn.description || "", attrs: { rows: 2 } });
      descTa.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.description = descTa.value.trim();
        onUpdate && onUpdate(next);
      });
      const enabledToggle = ui.toggle("Enabled for automatic watcher", {
        description: "When on, the watcher starts runs on automatic triggers.",
        checked: Boolean(currentDefn.enabled),
        onChange(on) {
          const next = fm.clone(currentDefn);
          next.enabled = on;
          onUpdate && onUpdate(next);
        },
      });
      const rulesIn = el("input", {
        type: "text",
        class: "mono",
        value: (currentDefn.security && currentDefn.security.rules_file) || ".agent-workbench/factory-security.md",
      });
      rulesIn.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.security = { ...(next.security || {}), rules_file: rulesIn.value.trim() };
        onUpdate && onUpdate(next);
      });

      const iterIn = el("input", { type: "number", value: String((currentDefn.limits && currentDefn.limits.max_iterations) || 3), attrs: { min: 1, max: 20 } });
      iterIn.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.limits = { ...(next.limits || {}), max_iterations: parseInt(iterIn.value, 10) || 3 };
        onUpdate && onUpdate(next);
      });
      const minIn = el("input", { type: "number", value: String((currentDefn.limits && currentDefn.limits.max_minutes) || 30), attrs: { min: 1, max: 1440 } });
      minIn.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.limits = { ...(next.limits || {}), max_minutes: parseInt(minIn.value, 10) || 30 };
        onUpdate && onUpdate(next);
      });
      const dayIn = el("input", { type: "number", value: String((currentDefn.limits && currentDefn.limits.max_runs_per_day) || 20), attrs: { min: 1, max: 500 } });
      dayIn.addEventListener("change", () => {
        const next = fm.clone(currentDefn);
        next.limits = { ...(next.limits || {}), max_runs_per_day: parseInt(dayIn.value, 10) || 20 };
        onUpdate && onUpdate(next);
      });

      root.append(
        ui.field("Factory name", nameIn).el,
        ui.field("Factory ID", idIn, { hint: "Saved as .agent-workbench/factories/<id>.json" }).el,
        ui.field("Description", descTa).el,
        enabledToggle.el,
        ui.field("Security rules file", rulesIn).el,
        ui.field("Max loop rounds", iterIn).el,
        ui.field("Time limit (minutes)", minIn).el,
        ui.field("Max runs per day", dayIn).el,
      );
    }

    return {
      el: root,
      setData(defn, selection, issues, nextAccounts) {
        currentDefn = defn;
        if (selection) currentSelection = selection;
        if (issues) currentIssues = issues;
        if (nextAccounts) accountList = nextAccounts;
        paint();
      },
    };
  };
})();
