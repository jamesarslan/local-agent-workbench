// Factory setup wizard: scans current project, recommends templates, configures questions, previews plan and applies.
(function () {
  "use strict";
  const AW = (window.AW = window.AW || {});
  const el = AW.el;
  const ui = AW.ui;

  AW.factoryWizard = {
    async open({ project, onCreated }) {
      const body = el("div", { class: "dialog-body fx-wiz-body" });
      const dlg = el(
        "dialog",
        { class: "dialog w-760" },
        el(
          "div",
          { class: "dialog-head" },
          el("h2", { class: "dialog-title", text: "Set up a software factory" }),
          el("button", { type: "button", class: "btn sm", text: "Close", attrs: { "data-close": "" } }),
        ),
        body,
      );
      document.body.append(dlg);
      const api = ui.dialog(dlg, { onClose: () => dlg.remove() });
      body.append(ui.skeleton(4, "Scanning project"));
      api.open();

      let scan = {};
      let templates = [];
      let accounts = [];
      try {
        const [scanRes, tplRes, acctRes] = await Promise.all([
          AW.request("factory-scan", { project }),
          AW.request("factory-templates"),
          AW.request("integration-list", { project }),
        ]);
        scan = scanRes.scan || scanRes || {};
        templates = Array.isArray(tplRes.templates) ? tplRes.templates : [];
        accounts = Array.isArray(acctRes.accounts) ? acctRes.accounts : [];
      } catch (thrown) {
        body.replaceChildren(ui.errorNotice(thrown));
        return;
      }

      const suggested = new Set(scan.suggested || []);
      let chosenId = (scan.suggested && scan.suggested[0]) || (templates[0] && templates[0].id) || "";
      let answers = {};
      let plan = null;
      const errors = el("div", { class: "adv-errors" });
      const configHost = el("div", { class: "fx-stack" });
      const planHost = el("div", { class: "fx-stack" });

      const scanBar = el("div", { class: "fx-wiz-scan" });
      scanBar.append(ui.chip(scan.git ? "Git repository" : "No git (read/report only)", scan.git ? "ok" : "warn"));
      for (const lang of scan.languages || []) scanBar.append(ui.chip(lang));
      if (scan.test_command && scan.test_command.length) scanBar.append(ui.chip("Tests: " + scan.test_command.join(" ")));
      scanBar.append(ui.chip(accounts.length + " plugin account(s)"));

      const tplGrid = el("div", { class: "fx-wiz-templates" });

      function paintTemplates() {
        tplGrid.replaceChildren();
        const ordered = [...templates].sort((a, b) => Number(suggested.has(b.id)) - Number(suggested.has(a.id)));
        for (const tpl of ordered) {
          const btn = el(
            "button",
            {
              type: "button",
              class: "fx-wiz-tpl",
              attrs: { "aria-pressed": String(tpl.id === chosenId) },
              on: {
                click() {
                  chosenId = tpl.id;
                  answers = {};
                  plan = null;
                  planHost.replaceChildren();
                  paintTemplates();
                  paintQuestions();
                },
              },
            },
            el("span", { class: "fx-wiz-tpl-title", text: tpl.name }),
            el("span", { class: "fx-wiz-tpl-desc", text: tpl.summary || tpl.description || "" }),
            el(
              "div",
              { class: "fx-card-meta" },
              suggested.has(tpl.id) ? ui.chip("Recommended", "ok") : null,
              tpl.trigger ? ui.chip(tpl.trigger.replace(/^trigger\./, "")) : null,
            ),
          );
          tplGrid.append(btn);
        }
      }

      function paintQuestions() {
        configHost.replaceChildren();
        const tpl = templates.find((t) => t.id === chosenId);
        if (!tpl) return;
        const questions = tpl.questions || [];
        if (questions.length) {
          configHost.append(el("h3", { class: "panel-title", text: "Configure " + tpl.name }));
          for (const q of questions) {
            const def = q.kind === "argv" && scan.test_command && (!q.default || !q.default.length) ? scan.test_command : q.default;
            if (answers[q.id] === undefined && def !== undefined) answers[q.id] = def;
            if (q.kind === "account") {
              const sel = el("select");
              const matching = accounts.filter((a) => !q.service || a.service === q.service);
              sel.append(el("option", { value: "", text: matching.length ? "Choose saved account…" : "Add in Settings → Plugins first" }));
              for (const a of matching) sel.append(el("option", { value: a.id, text: a.name }));
              sel.value = String(answers[q.id] || "");
              sel.addEventListener("change", () => (answers[q.id] = sel.value));
              configHost.append(ui.field(q.label, sel, { hint: q.help }).el);
            } else if (q.kind === "argv") {
              const ta = el("textarea", {
                class: "mono",
                value: Array.isArray(answers[q.id]) ? answers[q.id].join("\n") : "",
                attrs: { rows: 2 },
              });
              ta.addEventListener("change", () => {
                answers[q.id] = ta.value
                  .split(/\r?\n/)
                  .map((s) => s.trim())
                  .filter(Boolean);
              });
              configHost.append(ui.field(q.label, ta, { hint: q.help }).el);
            } else if (q.kind === "choice" && Array.isArray(q.choices)) {
              const sel = el("select");
              for (const c of q.choices) sel.append(el("option", { value: c, text: c }));
              sel.value = String(answers[q.id] || q.choices[0] || "");
              sel.addEventListener("change", () => (answers[q.id] = sel.value));
              configHost.append(ui.field(q.label, sel, { hint: q.help }).el);
            } else {
              const inp = el("input", { type: "text", value: String(answers[q.id] || "") });
              inp.addEventListener("change", () => (answers[q.id] = inp.value.trim()));
              configHost.append(ui.field(q.label, inp, { hint: q.help }).el);
            }
          }
        }

        const previewBtn = ui.button("Preview setup plan", {
          kind: "primary",
          pending: "Building plan…",
          async onClick() {
            ui.clearError(errors);
            planHost.replaceChildren();
            try {
              const rendered = await AW.request("factory-template-render", {
                project,
                template: chosenId,
                answers,
              });
              const defn = rendered.factory || rendered;
              if (rendered.exists && rendered.suggested_id) defn.id = rendered.suggested_id;
              plan = await AW.request("factory-setup-plan", {
                project,
                factories: [defn],
                rules: true,
              });
              paintPlan();
            } catch (thrown) {
              ui.showError(errors, thrown);
            }
          },
        });
        configHost.append(el("div", { class: "actions" }, previewBtn));
      }

      function paintPlan() {
        planHost.replaceChildren();
        if (!plan) return;
        const preview = el("pre", { class: "fx-wiz-preview", text: "Select a file above to inspect its content." });
        const table = ui.planTable(plan.items || [], {
          onSelect: (item) => {
            preview.textContent = item.diff || item.content || "";
          },
        });
        const applyBtn = ui.button("Create factory files", {
          kind: "primary",
          pending: "Writing…",
          async onClick() {
            ui.clearError(errors);
            const confirmed = table.confirmed();
            if (!confirmed.length) {
              ui.showError(errors, { message: "Select at least one file to write." });
              return;
            }
            try {
              const res = await AW.request("factory-setup-apply", {
                project,
                plan_id: plan.id,
                confirmed,
              });
              api.close(true);
              ui.toast("Created " + (res.written ? res.written.length : 0) + " file(s).", { kind: "ok" });
              onCreated && onCreated(res.factories && res.factories[0]);
            } catch (thrown) {
              ui.showError(errors, thrown);
            }
          },
        });
        planHost.append(el("h3", { class: "panel-title", text: "Files to write" }), table.el, preview, el("div", { class: "actions" }, applyBtn));
      }

      paintTemplates();
      paintQuestions();
      body.replaceChildren(
        scanBar,
        el("h3", { class: "panel-title", text: "Choose a template (" + templates.length + " built-in)" }),
        tplGrid,
        configHost,
        planHost,
        errors,
      );
    },
  };
})();
