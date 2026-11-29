// Settings, Plugins: the catalogue of MCP services, named accounts with secrets in the keychain, which agents and folders get them, export and import.
(function () {
  "use strict";
  const AW = window.AW;
  const el = AW.el;
  const ui = AW.ui;

  const CAT_LABELS = {
    all: "All",
    builtin: "Built-in",
    code: "Code",
    messaging: "Messaging",
    data: "Data",
    cloud: "Cloud",
    search: "Search",
    voice: "Voice",
    browser: "Browser",
    automation: "Automation",
  };

  function makeDialog(title, widthClass) {
    const body = el("div", { class: "dialog-body plug-dialog-body" });
    const titleNode = el("h2", { class: "dialog-title", text: title });
    const closeBtn = el("button", { type: "button", class: "btn sm", text: "Close", attrs: { "data-close": "" } });
    const dlg = el(
      "dialog",
      { class: "dialog " + (widthClass || "w-580") },
      el("div", { class: "dialog-head" }, titleNode, closeBtn),
      body,
    );
    document.body.append(dlg);
    const api = ui.dialog(dlg, {
      onClose() {
        dlg.remove();
      },
    });
    return { dlg, body, api };
  }

  function serviceLabel(servicesById, id) {
    const s = servicesById.get(id);
    return s ? s.label : id;
  }

  function openAccountDialog(service, existing, onSaved) {
    const isEdit = Boolean(existing);
    const { body, api } = makeDialog((isEdit ? "Edit " : "Add ") + service.label, "w-760");
    const errors = el("div", { class: "adv-errors" });

    if (service.setup && service.setup.length) {
      const list = el("ol", { class: "plug-steps" }, service.setup.map((step) => el("li", { text: step })));
      const box = el("details", { attrs: { open: !isEdit } }, el("summary", { text: "Setup guide" }), list);
      if (service.scopes_note) box.append(el("p", { class: "hint", text: service.scopes_note }));
      body.append(box);
    }
    if (service.warning) body.append(ui.notice("warn", service.warning));

    const labelInput = el("input", {
      type: "text",
      value: existing ? existing.label || "" : "",
      attrs: { placeholder: "Work, Personal, or team name", autocomplete: "off" },
    });
    if (service.id === "github") {
      const oauthHost = el("div", { class: "plug-stack" });
      const oauthBtn = ui.button("Connect with GitHub OAuth (gh)", {
        kind: "primary",
        pending: "Connecting…",
        async onClick() {
          ui.clearError(errors);
          oauthHost.replaceChildren();
          try {
            const res = await AW.request("integration-github-oauth", {
              id: existing ? existing.id : undefined,
              label: labelInput.value.trim(),
            });
            if (res && res.connected) {
              api.close(true);
              ui.toast("Connected GitHub via OAuth (token saved in keychain).", { kind: "ok" });
              onSaved();
              return;
            }
            const extra = [];
            if (res && res.needs_login && AW.tools) {
              extra.push({
                label: "Sign in to GitHub in browser",
                primary: true,
                run: () => AW.tools.install("GitHub CLI", { verb: "Login" }),
              });
            }
            if (res && res.needs_cli) {
              extra.push({ label: "Open Settings → Setup", run: () => AW.advanced.open("Setup", { tool: "GitHub CLI" }) });
            }
            oauthHost.replaceChildren(ui.notice("info", (res && res.message) || "Sign in with GitHub CLI first.", { actions: extra }));
          } catch (thrown) {
            ui.showError(errors, thrown);
          }
        },
      });
      body.append(
        ui.notice("info", "Sign in with GitHub OAuth through GitHub CLI without manually creating a personal access token, or paste a token below.", {
          actions: [oauthBtn],
        }),
        oauthHost,
      );
    }
    body.append(ui.field("Account name", labelInput, { hint: "Short name to distinguish multiple accounts for this service." }).el);

    const fieldInputs = new Map();
    const secretInputs = new Map();
    const forgetBoxes = new Map();

    for (const field of service.fields || []) {
      const slot = field.slot;
      if (field.secret) {
        const hasExisting = Boolean(existing && existing.has && existing.has[slot]);
        const input = el("input", {
          type: "password",
          attrs: {
            placeholder: hasExisting ? "Saved in keychain — leave empty to keep" : field.placeholder || "Stored in system credential vault",
            autocomplete: "new-password",
          },
        });
        secretInputs.set(slot, input);
        const wrap = ui.field(field.label + (field.required ? " *" : ""), input, { hint: field.help });
        body.append(wrap.el);
        if (hasExisting) {
          const forget = el("input", { type: "checkbox" });
          forgetBoxes.set(slot, forget);
          body.append(el("label", { class: "check" }, forget, "Remove saved " + field.label + " from keychain"));
        }
      } else {
        const currentVal = existing && existing.fields && existing.fields[slot] !== undefined ? existing.fields[slot] : field.default ?? "";
        const input = el("input", {
          type: field.kind === "number" ? "number" : "text",
          value: String(currentVal),
          attrs: { placeholder: field.placeholder || "", autocomplete: "off", spellcheck: "false" },
        });
        fieldInputs.set(slot, input);
        body.append(ui.field(field.label + (field.required ? " *" : ""), input, { hint: field.help }).el);
      }
    }

    const saveBtn = ui.button(isEdit ? "Save changes" : "Save account", {
      kind: "primary",
      pending: "Saving…",
      async onClick() {
        ui.clearError(errors);
        const fields = {};
        for (const [slot, input] of fieldInputs) {
          const val = input.value.trim();
          if (val !== "") fields[slot] = val;
        }
        const secrets = {};
        for (const [slot, input] of secretInputs) {
          if (input.value !== "") secrets[slot] = input.value;
        }
        const forget = [];
        for (const [slot, box] of forgetBoxes) {
          if (box.checked) forget.push(slot);
        }
        try {
          await AW.request("integration-account-save", {
            id: existing ? existing.id : undefined,
            service: service.id,
            label: labelInput.value.trim(),
            fields,
            secrets,
            forget,
          });
        } catch (thrown) {
          ui.showError(errors, thrown);
          return;
        }
        api.close(true);
        ui.toast(isEdit ? "Account updated." : "Account saved in keychain.", { kind: "ok" });
        onSaved();
      },
    });
    body.append(errors, el("div", { class: "actions" }, saveBtn, ui.button("Cancel", { onClick: () => api.close(null) })));
    api.open();
  }

  function openExportDialog(accounts, currentProject) {
    const { body, api } = makeDialog("Export plugin connections", "w-580");
    const errors = el("div", { class: "adv-errors" });
    const scope = ui.segmented(
      "Scope",
      [
        { value: "all", label: "All accounts (" + accounts.length + ")" },
        ...(currentProject ? [{ value: "project", label: "Current project only" }] : []),
      ],
      "all",
    );
    const encToggle = ui.toggle("Encrypt backup with passphrase (includes secrets)", {
      description: "Off exports settings and switches only without secrets. On encrypts secrets with AES-256-GCM so you can restore on another computer.",
      checked: false,
    });
    const passInput = el("input", {
      type: "password",
      attrs: { placeholder: "At least 8 characters", autocomplete: "new-password" },
    });
    const passField = ui.field("Backup passphrase", passInput, { hint: "Remember this passphrase — Workbench does not store it." });
    passField.el.hidden = true;
    encToggle.input.addEventListener("change", () => {
      passField.el.hidden = !encToggle.input.checked;
    });

    const outArea = el("textarea", { class: "plug-code", attrs: { readonly: true, spellcheck: "false" }, hidden: true });
    const copyBtn = ui.button("Copy JSON", {
      icon: "copy",
      onClick: async () => {
        const ok = await AW.clipboard.write(outArea.value);
        ui.toast(ok ? "Backup JSON copied to clipboard." : "Could not copy to clipboard.", { kind: ok ? "ok" : "warn" });
      },
    });
    copyBtn.hidden = true;

    const genBtn = ui.button("Create backup", {
      kind: "primary",
      pending: "Exporting…",
      async onClick() {
        ui.clearError(errors);
        const payload = { project: scope.value() === "project" ? currentProject : undefined };
        if (encToggle.input.checked) {
          if (passInput.value.length < 8) {
            ui.showError(errors, { message: "Enter a passphrase of at least 8 characters." });
            return;
          }
          payload.passphrase = passInput.value;
        }
        try {
          const bundle = await AW.request("integration-export", payload);
          outArea.value = JSON.stringify(bundle, null, 2);
          outArea.hidden = false;
          copyBtn.hidden = false;
          ui.toast(encToggle.input.checked ? "Encrypted backup created." : "Secret-free export created.", { kind: "ok" });
        } catch (thrown) {
          ui.showError(errors, thrown);
        }
      },
    });

    body.append(scope.el, encToggle.el, passField.el, el("div", { class: "actions" }, genBtn, copyBtn), outArea, errors);
    api.open();
  }

  function openImportDialog(currentProject, onDone) {
    const { body, api } = makeDialog("Import plugin connections", "w-760");
    const errors = el("div", { class: "adv-errors" });
    const textArea = el("textarea", {
      class: "plug-code",
      attrs: { placeholder: "Paste exported Plugins JSON here…", spellcheck: "false" },
    });
    const passInput = el("input", {
      type: "password",
      attrs: { placeholder: "Only needed for encrypted backups", autocomplete: "off" },
    });
    const enableInProject = ui.toggle("Enable imported accounts in current project", {
      description: currentProject ? AW.fmt.path(currentProject) : "No project selected.",
      checked: Boolean(currentProject),
    });
    if (!currentProject) enableInProject.input.disabled = true;

    const reviewHost = el("div", { class: "plug-stack" });

    const previewBtn = ui.button("Review import", {
      kind: "primary",
      pending: "Checking…",
      async onClick() {
        ui.clearError(errors);
        reviewHost.replaceChildren();
        try {
          const plan = await AW.request("integration-import-plan", {
            text: textArea.value.trim(),
            project: enableInProject.input.checked && currentProject ? currentProject : undefined,
            passphrase: passInput.value || undefined,
          });
          for (const note of plan.notes || []) reviewHost.append(ui.notice(plan.encrypted ? "ok" : "info", note));
          const list = el("div", { class: "plug-import-list" });
          const checks = [];
          for (const item of plan.items || []) {
            const creatable = item.action === "create";
            const box = el("input", { type: "checkbox", checked: creatable, disabled: !creatable });
            if (creatable) checks.push({ ref: item.ref, box });
            const main = el(
              "div",
              { class: "plug-import-main" },
              el("strong", { text: (item.service_label || item.service) + (item.label ? " · " + item.label : "") }),
              item.runs ? el("span", { class: "hint mono", text: item.runs }) : null,
              item.reason ? el("span", { class: "hint", text: item.reason }) : null,
              item.restores_secrets && item.restores_secrets.length
                ? ui.chip("Restores " + item.restores_secrets.length + " secret(s) to keychain", "ok")
                : null,
            );
            list.append(el("label", { class: "plug-import-row" }, box, main));
          }
          const applyBtn = ui.button("Import selected", {
            kind: "primary",
            pending: "Importing…",
            async onClick() {
              ui.clearError(errors);
              const confirmed = checks.filter((c) => c.box.checked).map((c) => c.ref);
              if (!confirmed.length) {
                ui.showError(errors, { message: "Select at least one account to import." });
                return;
              }
              try {
                const res = await AW.request("integration-import-apply", { plan: plan.id, confirmed });
                api.close(true);
                ui.toast("Imported " + (res.created ? res.created.length : 0) + " account(s).", { kind: "ok" });
                onDone();
              } catch (thrown) {
                ui.showError(errors, thrown);
              }
            },
          });
          reviewHost.append(list, el("div", { class: "actions" }, applyBtn));
        } catch (thrown) {
          ui.showError(errors, thrown);
        }
      },
    });

    body.append(
      ui.field("Backup JSON", textArea).el,
      ui.field("Passphrase (if encrypted)", passInput).el,
      enableInProject.el,
      el("div", { class: "actions" }, previewBtn),
      reviewHost,
      errors,
    );
    api.open();
  }

  function openCopyDialog(currentProject, onDone) {
    const { body, api } = makeDialog("Copy plugin accounts between projects", "w-580");
    const errors = el("div", { class: "adv-errors" });
    const folders = (AW.state.folders || []).map((f) => f.path).filter(Boolean);
    const fromInput = el("input", {
      type: "text",
      class: "mono",
      value: currentProject || folders[0] || "",
      attrs: { placeholder: "Source project folder path", spellcheck: "false" },
    });
    const toInput = el("input", {
      type: "text",
      class: "mono",
      value: folders.find((p) => p !== currentProject) || "",
      attrs: { placeholder: "Target project folder path", spellcheck: "false" },
    });
    const runBtn = ui.button("Copy enabled accounts", {
      kind: "primary",
      pending: "Copying…",
      async onClick() {
        ui.clearError(errors);
        try {
          const res = await AW.request("integration-copy", { from: fromInput.value.trim(), to: toInput.value.trim() });
          api.close(true);
          ui.toast("Enabled " + (res.copied ? res.copied.length : 0) + " account(s) in target project.", { kind: "ok" });
          onDone();
        } catch (thrown) {
          ui.showError(errors, thrown);
        }
      },
    });
    body.append(
      ui.field("From project folder", fromInput).el,
      ui.field("To project folder", toInput).el,
      errors,
      el("div", { class: "actions" }, runBtn, ui.button("Cancel", { onClick: () => api.close(null) })),
    );
    api.open();
  }

  async function renderPlugins(body, ctx) {
    const project = AW.project.current() || "";
    const [catRes, listRes] = await Promise.all([
      AW.request("integration-catalog"),
      AW.request("integration-list", project ? { project } : {}),
    ]);
    if (!ctx.alive()) return;

    const services = Array.isArray(catRes.services) ? catRes.services : [];
    const harnesses = Array.isArray(catRes.harnesses) ? catRes.harnesses : [];
    const vault = listRes.vault || catRes.vault || { available: false, reason: "" };
    const accounts = Array.isArray(listRes.accounts) ? listRes.accounts : [];
    const servicesById = new Map(services.map((s) => [s.id, s]));

    const root = el("div", { class: "plug-stack" });

    // Vault banner
    if (!vault.available) {
      root.append(ui.notice("warn", vault.reason || "System credential vault is unavailable; secrets cannot be saved."));
    } else {
      root.append(
        ui.notice("info", "Secrets stay in your computer's credential vault (" + (vault.backend || "system keychain") + ") and are never written into project files."),
      );
    }

    // Saved accounts panel
    const accountsPanel = ui.panel("Saved accounts", {
      count: accounts.length,
      actions: [
        { label: "Export / Backup", run: () => openExportDialog(accounts, project) },
        { label: "Import", run: () => openImportDialog(project, () => ctx.rerender()) },
        { label: "Copy to project", run: () => openCopyDialog(project, () => ctx.rerender()) },
      ],
    });

    if (!accounts.length) {
      accountsPanel.body.append(ui.empty("No plugin accounts saved yet. Choose a service below to connect one."));
    } else {
      const listNode = el("div", { class: "plug-accounts" });
      for (const acct of accounts) {
        const svc = servicesById.get(acct.service);
        const testHost = el("div");
        const missing = Array.isArray(acct.missing) ? acct.missing : [];
        const markKind = missing.length ? "warn" : acct.tested && acct.tested.ok ? "ok" : "idle";

        const testBtn = ui.button("Test", {
          small: true,
          pending: "Testing…",
          async onClick() {
            testHost.replaceChildren();
            try {
              const handle = await AW.jobs.run("integration-test", { id: acct.id }, { title: "Test " + acct.name });
              const result = await handle.done;
              const tools = Array.isArray(result && result.tools) ? result.tools : [];
              const msg =
                result && result.kind === "imap"
                  ? "Connected to mailbox (" + (result.messages || 0) + " messages)."
                  : "Connected — found " + tools.length + " tool(s) in " + (result ? result.seconds : 0) + " s.";
              const box = ui.notice("ok", msg);
              if (tools.length) {
                box.append(el("div", { class: "plug-tools-list" }, tools.slice(0, 24).map((t) => ui.chip(t))));
              }
              testHost.replaceChildren(box);
            } catch (thrown) {
              testHost.replaceChildren(ui.errorNotice(thrown));
            }
          },
        });

        const editBtn = ui.button("Edit", {
          small: true,
          onClick: () => svc && openAccountDialog(svc, acct, () => ctx.rerender()),
        });

        const deleteBtn = ui.button("Remove", {
          small: true,
          kind: "danger",
          async onClick() {
            const ok = await ui.confirm({
              text: "Remove " + acct.name + " and delete its secrets from the keychain?",
              ok: "Remove",
              cancel: "Keep",
              danger: true,
            });
            if (!ok) return;
            await AW.request("integration-account-delete", { id: acct.id });
            ui.toast("Removed " + acct.name + ".", { kind: "ok" });
            ctx.rerender();
          },
        });

        const switches = el("div", { class: "plug-switches" });
        // Read-only switch
        const roBtn = el("button", {
          type: "button",
          class: "plug-cli-pill",
          text: acct.read_only ? "Read-only: On" : "Read-only: Off",
          attrs: { "aria-pressed": String(Boolean(acct.read_only)) },
          on: {
            async click() {
              const next = !acct.read_only;
              await AW.request("integration-toggle", { id: acct.id, read_only: next });
              ctx.rerender();
            },
          },
        });
        switches.append(roBtn);

        // Current project toggle (+ exclusive switcher when multiple accounts share the same service)
        if (project) {
          const onProj = Boolean(acct.project_on);
          const siblings = accounts.filter((a) => a.service === acct.service);
          const projBtn = el("button", {
            type: "button",
            class: "plug-cli-pill",
            text: "This project: " + (onProj ? "On" : "Off"),
            attrs: { "aria-pressed": String(onProj) },
            on: {
              async click() {
                await AW.request("integration-toggle", { id: acct.id, project, on: !onProj });
                ctx.rerender();
              },
            },
          });
          switches.append(projBtn);
          if (siblings.length > 1 && !onProj) {
            switches.append(
              el("button", {
                type: "button",
                class: "plug-cli-pill",
                text: "Switch active here",
                title: "Turn this account on for the current project and switch other " + serviceLabel(servicesById, acct.service) + " accounts off.",
                on: {
                  async click() {
                    await AW.request("integration-toggle", { id: acct.id, project, on: true, exclusive: true });
                    ui.toast("Switched " + serviceLabel(servicesById, acct.service) + " to " + acct.label + " for this project.", { kind: "ok" });
                    ctx.rerender();
                  },
                },
              }),
            );
          }
        }

        // Per-CLI harness switches
        for (const h of harnesses) {
          const on = Boolean(acct.harnesses && acct.harnesses[h.id]);
          const pill = el("button", {
            type: "button",
            class: "plug-cli-pill",
            text: h.label,
            title: h.note || "",
            attrs: {
              "aria-pressed": String(on),
              "aria-disabled": h.delivers ? undefined : "true",
            },
            on: {
              async click() {
                if (!h.delivers) return;
                await AW.request("integration-toggle", { id: acct.id, harness: h.id, on: !on });
                ctx.rerender();
              },
            },
          });
          switches.append(pill);
        }

        const meta = el("div", { class: "plug-account-meta" }, ui.chip(serviceLabel(servicesById, acct.service)));
        if (missing.length) meta.append(ui.chip("Missing: " + missing.join(", "), "warn"));
        if (acct.tested && acct.tested.ok) meta.append(ui.chip("Tested · " + acct.tested.count + " tools", "ok"));

        const card = el(
          "div",
          { class: "plug-account" },
          el(
            "div",
            { class: "plug-account-head" },
            el("div", { class: "plug-account-title" }, ui.mark(markKind), el("span", { class: "plug-account-name", text: acct.name }), meta),
            el("div", { class: "actions" }, testBtn, editBtn, deleteBtn),
          ),
          switches,
          testHost,
        );
        listNode.append(card);
      }
      accountsPanel.body.append(listNode);
    }
    root.append(accountsPanel.el);

    // Catalogue panel
    const catPanel = ui.panel("Service catalogue", { count: services.length });
    let activeCat = "all";
    let query = "";
    const categories = ["all", "builtin", ...Array.from(new Set(services.map((s) => s.category).filter(Boolean)))];

    const searchInput = el("input", {
      type: "search",
      class: "plug-search",
      attrs: { placeholder: "Search services (Slack, GitHub, Voice, Postgres…)", "aria-label": "Search services" },
    });
    const catBar = el("div", { class: "plug-cats" });
    const grid = el("div", { class: "plug-grid" });

    function paintCatalogue() {
      const q = query.trim().toLowerCase();
      const filtered = services.filter((s) => {
        if (activeCat === "builtin" && s.version !== "builtin") return false;
        if (activeCat !== "all" && activeCat !== "builtin" && s.category !== activeCat) return false;
        if (!q) return true;
        return (s.label + " " + s.id + " " + s.summary + " " + s.category + " " + s.publisher).toLowerCase().includes(q);
      });
      catPanel.setCount(filtered.length);
      grid.replaceChildren();
      if (!filtered.length) {
        grid.append(ui.empty("No services match your filter."));
        return;
      }
      for (const svc of filtered) {
        const badges = el("div", { class: "plug-card-badges" });
        if (svc.version === "builtin") badges.append(ui.chip("Built-in", "ok"));
        if (svc.triggers) badges.append(ui.chip("Factory trigger"));
        if (svc.read_only_enforced) badges.append(ui.chip("Read-only mode"));
        if (svc.transport === "none") badges.append(ui.chip("Trigger account"));
        const count = accounts.filter((a) => a.service === svc.id).length;
        if (count) badges.append(ui.chip(count + " connected", "ok"));

        const stepsDetails = el(
          "details",
          null,
          el("summary", { text: "Setup instructions (" + (svc.setup ? svc.setup.length : 0) + " steps)" }),
          el("ol", { class: "plug-steps" }, (svc.setup || []).map((st) => el("li", { text: st }))),
        );

        const addBtn = ui.button(count ? "Add another" : "Connect", {
          small: true,
          kind: count ? undefined : "primary",
          onClick: () => openAccountDialog(svc, null, () => ctx.rerender()),
        });

        grid.append(
          el(
            "article",
            { class: "plug-card" },
            el(
              "div",
              { class: "plug-card-head" },
              el("div", null, el("h3", { class: "plug-card-title", text: svc.label }), el("span", { class: "plug-card-pub", text: svc.publisher + " · " + svc.category })),
            ),
            el("p", { class: "plug-card-summary", text: svc.summary }),
            badges,
            stepsDetails,
            el("div", { class: "plug-card-foot" }, el("span", { class: "hint", text: svc.network || "Local" }), addBtn),
          ),
        );
      }
    }

    for (const cat of categories) {
      const btn = el("button", {
        type: "button",
        class: "plug-cat",
        text: CAT_LABELS[cat] || cat,
        attrs: { "aria-pressed": String(cat === activeCat) },
        on: {
          click() {
            activeCat = cat;
            for (const other of catBar.children) other.setAttribute("aria-pressed", String(other === btn));
            paintCatalogue();
          },
        },
      });
      catBar.append(btn);
    }
    searchInput.addEventListener("input", () => {
      query = searchInput.value;
      paintCatalogue();
    });

    catPanel.body.append(el("div", { class: "plug-toolbar" }, searchInput, catBar), grid);
    paintCatalogue();
    root.append(catPanel.el);
    body.replaceChildren(root);
  }

  AW.advanced.section("Plugins", renderPlugins);
})();
