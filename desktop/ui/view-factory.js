// Factory view: manage project factories, full-width n8n-style graph editor, dedicated 2.5D game-like floor watcher, live runs and benchmarks.
(function () {
  "use strict";
  const AW = (window.AW = window.AW || {});
  const el = AW.el;
  const ui = AW.ui;
  const fm = AW.factoryModel;

  function promptModal(title, message, { inputLabel, required, confirmText = "Start run" } = {}) {
    return new Promise((resolve) => {
      const body = el("div", { class: "dialog-body fx-stack" });
      const dlg = el(
        "dialog",
        { class: "dialog w-580" },
        el("div", { class: "dialog-head" }, el("h2", { class: "dialog-title", text: title }), el("button", { type: "button", class: "btn sm", text: "Close", attrs: { "data-close": "" } })),
        body,
      );
      document.body.append(dlg);
      const api = ui.dialog(dlg, {
        onClose(val) {
          dlg.remove();
          resolve(val);
        },
      });
      if (message) body.append(el("p", { text: message }));
      let input = null;
      const err = el("p", { class: "field-error", hidden: true });
      if (inputLabel) {
        input = el("textarea", { attrs: { rows: 3, placeholder: inputLabel } });
        body.append(ui.field(inputLabel, input).el, err);
      }
      body.append(
        el(
          "div",
          { class: "actions" },
          ui.button(confirmText, {
            kind: "primary",
            onClick() {
              const val = input ? input.value.trim() : "";
              if (required && !val) {
                err.textContent = "Please enter the required input before starting.";
                err.hidden = false;
                return;
              }
              api.close({ confirmed: true, text: val });
            },
          }),
          ui.button("Cancel", { onClick: () => api.close(null) }),
        ),
      );
      api.open();
    });
  }

  let viewState = {
    tab: "factories",
    project: "",
    catalog: null,
    accounts: [],
    factories: [],
    runs: [],
    watcher: null,
    editingId: null,
    editingDefn: null,
    editingSha: "",
    selectedRunId: null,
  };
  let parts = null;
  let canvasApi = null;
  let inspectorApi = null;
  let runMonitorApi = null;
  let floorStageApi = null;
  let floorPollTimer = null;
  let unsubFolder = null;

  function cleanupDynamic() {
    if (runMonitorApi) {
      runMonitorApi.destroy();
      runMonitorApi = null;
    }
    if (floorStageApi) {
      floorStageApi.destroy();
      floorStageApi = null;
    }
    if (floorPollTimer) {
      clearTimeout(floorPollTimer);
      floorPollTimer = null;
    }
  }

  async function ensureLoadedFactory(preferredId) {
    const id = preferredId || viewState.editingId || (viewState.factories[0] && viewState.factories[0].id);
    if (!id) return null;
    if (viewState.editingDefn && viewState.editingId === id) return viewState.editingDefn;
    try {
      const got = await AW.request("factory-get", { project: viewState.project, id });
      viewState.editingId = id;
      viewState.editingDefn = got.factory || got;
      viewState.editingSha = got.sha || "";
      return viewState.editingDefn;
    } catch {
      return null;
    }
  }

  async function refreshAll() {
    const project = AW.project.current() || "";
    const folderChanged = project !== viewState.project;
    viewState.project = project;
    if (folderChanged) {
      viewState.editingId = null;
      viewState.editingDefn = null;
      viewState.editingSha = "";
      viewState.selectedRunId = null;
    }
    if (!parts) return;
    if (!project) {
      cleanupDynamic();
      parts.content.classList.remove("fx-fullbleed");
      parts.content.replaceChildren(ui.empty("Choose a project folder in the header to create or run software factories."));
      return;
    }
    try {
      const [catRes, listRes, runsRes, watchRes, acctRes] = await Promise.all([
        viewState.catalog ? Promise.resolve(viewState.catalog) : AW.request("factory-catalog"),
        AW.request("factory-list", { project }),
        AW.request("factory-run-list", { project, limit: 40 }),
        AW.request("factory-watch-status"),
        AW.request("integration-list", { project }),
      ]);
      viewState.catalog = catRes;
      viewState.factories = Array.isArray(listRes.factories) ? listRes.factories : [];
      viewState.runs = Array.isArray(runsRes.runs) ? runsRes.runs : [];
      viewState.watcher = watchRes.status || watchRes;
      viewState.accounts = Array.isArray(acctRes.accounts) ? acctRes.accounts : [];
      if ((viewState.tab === "editor" || viewState.tab === "floor") && !viewState.editingDefn && viewState.factories.length) {
        await ensureLoadedFactory(viewState.factories[0].id);
      }
      paintWatcher();
      paintTab();
    } catch (thrown) {
      parts.content.replaceChildren(ui.errorNotice(thrown, { retry: refreshAll }));
    }
  }

  function paintWatcher() {
    if (!parts || !parts.watcher) return;
    const w = viewState.watcher || { running: false };
    parts.watcher.replaceChildren(
      ui.mark(w.running ? "ok" : "idle"),
      el("span", { text: w.running ? "Watcher on" : "Watcher off" }),
      w.running
        ? ui.button("Stop", {
            small: true,
            async onClick() {
              await AW.request("factory-watch-stop");
              refreshAll();
            },
          })
        : ui.button("Start", {
            small: true,
            async onClick() {
              await AW.request("factory-watch-start");
              refreshAll();
            },
          }),
    );
  }

  async function startFactoryRun(factoryRow, { goTo = "floor" } = {}) {
    const project = viewState.project;
    let payload = undefined;
    let defn = null;
    try {
      const got = await AW.request("factory-get", { project, id: factoryRow.id });
      defn = got.factory || got;
    } catch (thrown) {
      ui.toast(AW.asError(thrown).message, { kind: "danger" });
      return;
    }
    const trig = (defn.nodes || []).find((n) => String(n.type || "").startsWith("trigger."));
    if (trig && trig.type === "trigger.manual" && trig.config && (trig.config.input_prompt || trig.config.input_required)) {
      const ans = await promptModal("Start " + (defn.name || defn.id), "Provide input for this run.", {
        inputLabel: trig.config.input_prompt || "Run input",
        required: Boolean(trig.config.input_required),
      });
      if (!ans) return;
      if (ans.text) payload = { text: ans.text };
    }
    let res = await AW.request("factory-run-start", { project, id: factoryRow.id, payload });
    if (res && res.needs_review) {
      const ok = await promptModal(
        "Review factory before first run",
        res.message || "This factory file was modified outside Workbench. Review and confirm to trust and run it.",
        { confirmText: "Trust & run" },
      );
      if (!ok) return;
      res = await AW.request("factory-run-start", { project, id: factoryRow.id, payload, confirm_sha: res.sha });
    }
    if (res && res.started && res.run_id) {
      ui.toast("Factory run started.", { kind: "ok" });
      viewState.selectedRunId = res.run_id;
      viewState.editingId = factoryRow.id;
      viewState.editingDefn = defn;
      switchTab(goTo);
      refreshAll();
    }
  }

  async function openInEditor(id) {
    const loaded = await ensureLoadedFactory(id);
    if (loaded) switchTab("editor");
    else ui.toast("Could not open factory.", { kind: "danger" });
  }

  async function openInFloor(id) {
    const loaded = await ensureLoadedFactory(id);
    if (loaded) switchTab("floor");
    else ui.toast("Could not open factory floor.", { kind: "danger" });
  }

  function renderFactoriesTab() {
    const host = el("div", { class: "fx-stack" });
    if (!viewState.factories.length) {
      host.append(
        ui.empty("No software factories in this project yet. Use the Setup wizard to pick from 15 templates or start from scratch.", [
          {
            label: "Open setup wizard",
            primary: true,
            run: () =>
              AW.factoryWizard.open({
                project: viewState.project,
                onCreated: (id) => {
                  refreshAll().then(() => id && openInEditor(id));
                },
              }),
          },
          {
            label: "New blank factory",
            run: () => {
              viewState.editingId = null;
              viewState.editingDefn = fm.blankFactory("my-factory", "My factory");
              viewState.editingSha = "";
              switchTab("editor");
            },
          },
        ]),
      );
      return host;
    }

    const grid = el("div", { class: "fx-grid" });
    for (const row of viewState.factories) {
      const card = el(
        "article",
        { class: "fx-card" },
        el(
          "div",
          { class: "fx-card-head" },
          el("h3", { class: "fx-card-title" }, ui.mark(row.valid ? (row.enabled ? "ok" : "idle") : "down"), row.name || row.id),
          ui.chip((row.trigger || "manual").replace(/^trigger\./, "")),
        ),
        el("p", { class: "fx-card-desc", text: row.description || "No description." }),
        el(
          "div",
          { class: "fx-card-meta" },
          row.enabled ? ui.chip("Auto-watch on", "ok") : ui.chip("Manual only"),
          row.trusted ? ui.chip("Trusted", "ok") : ui.chip("Needs review", "warn"),
          row.valid ? null : ui.chip("Has errors", "danger"),
        ),
        el(
          "div",
          { class: "fx-card-foot" },
          el(
            "div",
            { class: "actions" },
            ui.button("Run", { small: true, kind: "primary", onClick: () => startFactoryRun(row, { goTo: "floor" }) }),
            ui.button("Edit", { small: true, onClick: () => openInEditor(row.id) }),
            ui.button("2.5D Floor", { small: true, onClick: () => openInFloor(row.id) }),
          ),
          ui.button("Delete", {
            small: true,
            kind: "danger",
            async onClick() {
              const ok = await ui.confirm({ text: "Delete factory " + (row.name || row.id) + "?", ok: "Delete", cancel: "Keep", danger: true });
              if (!ok) return;
              await AW.request("factory-delete", { project: viewState.project, id: row.id });
              ui.toast("Factory deleted.", { kind: "ok" });
              refreshAll();
            },
          }),
        ),
      );
      grid.append(card);
    }
    host.append(grid);
    return host;
  }

  function renderEditorTab() {
    if (!viewState.editingDefn) {
      viewState.editingDefn = fm.blankFactory("my-factory", "My factory");
      viewState.editingId = null;
      viewState.editingSha = "";
    }
    let liveIssues = [];
    let currentSelection = { kind: "factory", id: null };

    async function runValidate(defn) {
      try {
        const res = await AW.request("factory-validate", { project: viewState.project, factory: defn });
        liveIssues = Array.isArray(res.issues) ? res.issues : [];
        canvasApi.setIssues(liveIssues);
        inspectorApi.setData(defn, currentSelection, liveIssues, viewState.accounts);
        const errs = liveIssues.filter((i) => i.level === "error").length;
        ui.toast(errs ? errs + " validation error(s) found." : "Factory graph is valid.", { kind: errs ? "danger" : "ok" });
      } catch (thrown) {
        ui.toast(AW.asError(thrown).message, { kind: "danger" });
      }
    }

    async function runSave(defn) {
      try {
        const res = await AW.request("factory-save", {
          project: viewState.project,
          factory: defn,
          sha_before: viewState.editingSha || undefined,
          previous_id: viewState.editingId && viewState.editingId !== defn.id ? viewState.editingId : undefined,
        });
        if (!res.saved) {
          liveIssues = Array.isArray(res.issues) ? res.issues : [];
          canvasApi.setIssues(liveIssues);
          inspectorApi.setData(defn, currentSelection, liveIssues, viewState.accounts);
          ui.toast(res.message || "Could not save factory; check validation errors.", { kind: "danger" });
          return false;
        }
        viewState.editingId = defn.id;
        viewState.editingDefn = defn;
        viewState.editingSha = res.sha || "";
        liveIssues = Array.isArray(res.issues) ? res.issues : [];
        canvasApi.setIssues(liveIssues);
        inspectorApi.setData(defn, currentSelection, liveIssues, viewState.accounts);
        ui.toast("Factory saved.", { kind: "ok" });
        refreshAll();
        return true;
      } catch (thrown) {
        ui.toast(AW.asError(thrown).message, { kind: "danger" });
        return false;
      }
    }

    const shell = el("div", { class: "fxc-shell" });

    canvasApi = AW.factoryCanvas({
      catalog: viewState.catalog,
      factories: viewState.factories,
      async onPickFactory(id) {
        const loaded = await ensureLoadedFactory(id);
        if (loaded) {
          liveIssues = [];
          currentSelection = { kind: "factory", id: null };
          canvasApi.load(loaded, { fit: true });
          inspectorApi.setData(loaded, currentSelection, liveIssues, viewState.accounts);
        }
      },
      onToggleInspector(open) {
        shell.classList.toggle("inspector-collapsed", !open);
      },
      onChange(next) {
        viewState.editingDefn = next;
        inspectorApi.setData(next, currentSelection, liveIssues, viewState.accounts);
      },
      onSelect(sel) {
        currentSelection = sel;
        inspectorApi.setData(viewState.editingDefn, sel, liveIssues, viewState.accounts);
      },
      onValidate: runValidate,
      onSave: runSave,
      async onRun(defn) {
        const saved = await runSave(defn);
        if (saved) startFactoryRun({ id: defn.id, name: defn.name }, { goTo: "floor" });
      },
    });

    inspectorApi = AW.factoryInspector({
      catalog: viewState.catalog,
      accounts: viewState.accounts,
      onUpdate(next) {
        viewState.editingDefn = next;
        canvasApi.update(next, { record: true });
        inspectorApi.setData(next, currentSelection, liveIssues, viewState.accounts);
      },
      onFocusNode(nodeId) {
        canvasApi.select({ kind: "node", id: nodeId });
      },
      onDeleteNode(nodeId) {
        const next = fm.removeNode(viewState.editingDefn, nodeId);
        viewState.editingDefn = next;
        currentSelection = { kind: "factory", id: null };
        canvasApi.update(next, { record: true });
        canvasApi.select(currentSelection);
      },
      onDeleteEdge(edgeId) {
        const next = fm.removeEdge(viewState.editingDefn, edgeId);
        viewState.editingDefn = next;
        currentSelection = { kind: "factory", id: null };
        canvasApi.update(next, { record: true });
        canvasApi.select(currentSelection);
      },
    });

    shell.append(canvasApi.el, inspectorApi.el);
    canvasApi.load(viewState.editingDefn, { fit: true });
    inspectorApi.setData(viewState.editingDefn, currentSelection, liveIssues, viewState.accounts);
    return shell;
  }

  function renderFloorTab() {
    cleanupDynamic();
    const defn = viewState.editingDefn || fm.blankFactory("my-factory", "My factory");
    let activeRun = null;
    let selectedNodeId = null;

    const shell = el("div", { class: "fxr-floor-shell" });
    const side = el("aside", { class: "fxr-floor-side", attrs: { "aria-label": "Workstation inspector" } });

    const facSel = el("select", { class: "fxc-picker", attrs: { "aria-label": "Choose factory to watch" } });
    if (viewState.factories.length) {
      for (const f of viewState.factories) facSel.append(el("option", { value: f.id, text: f.name || f.id }));
      if (viewState.editingId) facSel.value = viewState.editingId;
    } else {
      facSel.append(el("option", { value: defn.id, text: defn.name || "Sample factory" }));
    }

    const runSel = el("select", { class: "fxc-picker", attrs: { "aria-label": "Choose run to watch" } });
    runSel.append(el("option", { value: "", text: "Live preview / Demo" }));
    for (const r of viewState.runs) {
      runSel.append(el("option", { value: r.id, text: (r.factory_name || r.factory_id) + " (" + r.status + ")" }));
    }
    if (viewState.selectedRunId && viewState.runs.some((r) => r.id === viewState.selectedRunId)) {
      runSel.value = viewState.selectedRunId;
    }

    let sideOpen = true;
    const toggleSideBtn = ui.button("Panel", {
      small: true,
      title: "Show or hide right crew panel",
      onClick() {
        sideOpen = !sideOpen;
        shell.classList.toggle("side-collapsed", !sideOpen);
      },
    });
    const runNowBtn = ui.button("Run", {
      small: true,
      onClick() {
        const fid = facSel.value || (viewState.editingDefn && viewState.editingDefn.id);
        if (fid && viewState.factories.some((f) => f.id === fid)) {
          startFactoryRun({ id: fid, name: fid }, { goTo: "floor" });
        } else {
          ui.toast("Save a factory first to start a live run.", { kind: "warn" });
        }
      },
    });

    function paintSide() {
      side.replaceChildren();
      const curDefn = (activeRun && activeRun.definition) || viewState.editingDefn || defn;
      const nodes = (curDefn && curDefn.nodes) || [];
      const states = (activeRun && activeRun.nodes) || {};

      side.append(
        el(
          "div",
          { class: "fxc-insp-head" },
          el("h3", { class: "fxc-insp-title", text: selectedNodeId ? "Workstation" : "Factory crew" }),
          selectedNodeId
            ? ui.button("All stations", {
                small: true,
                onClick() {
                  selectedNodeId = null;
                  if (floorStageApi) floorStageApi.setSelected(null);
                  paintSide();
                },
              })
            : null,
        ),
      );

      if (activeRun && activeRun.status === "waiting-approval" && activeRun.approval) {
        const app = activeRun.approval;
        side.append(
          el(
            "div",
            { class: "fxr-approval" },
            el("h3", { class: "fxr-approval-title", text: app.message || "Approval needed" }),
            el("span", { class: "fxr-digest", text: "SHA-256: " + String(app.digest || "").slice(0, 16) + "…" }),
            el(
              "div",
              { class: "actions" },
              ui.button("Review & approve", {
                small: true,
                kind: "primary",
                onClick() {
                  viewState.selectedRunId = activeRun.id;
                  switchTab("runs");
                },
              }),
            ),
          ),
        );
      }

      if (selectedNodeId) {
        const node = nodes.find((n) => n.id === selectedNodeId);
        if (node) {
          const st = states[node.id];
          side.append(
            el("strong", { text: node.name || node.id }),
            el("div", { class: "fx-card-meta" }, ui.chip(node.type), st ? ui.chip(st.status || "ok", st.status === "ok" ? "ok" : st.status === "failed" ? "danger" : "warn") : ui.chip("Standby")),
            el("p", { class: "hint", text: (st && st.summary) || (node.config && node.config.prompt) || "Click Demo patrol or Run now to watch this workstation operate." }),
          );
          if (st && st.text) {
            side.append(el("pre", { class: "fx-wiz-preview", text: st.text }));
          }
          side.append(
            ui.button("Open in Canvas editor", {
              small: true,
              onClick: () => switchTab("editor"),
            }),
          );
          return;
        }
      }

      side.append(
        el("p", { class: "hint", text: "Watch your local agent crew pass tasks across conveyor stations. Click any station on the floor to inspect its prompt or output." }),
      );
      for (const node of nodes) {
        const st = states[node.id];
        const mark = !st ? "idle" : st.status === "failed" ? "down" : st.status === "ok" ? "ok" : "busy";
        side.append(
          el(
            "button",
            {
              type: "button",
              class: "fxr-run-item",
              on: {
                click() {
                  selectedNodeId = node.id;
                  if (floorStageApi) floorStageApi.setSelected(node.id);
                  paintSide();
                },
              },
            },
            el("div", { class: "fxr-run-item-top" }, el("span", null, ui.mark(mark), " ", node.name || node.id), ui.chip(node.type.replace(/^trigger\.|^output\.|^gate\./, ""))),
            el("span", { class: "fxr-run-item-sub", text: (st && st.summary) || "Click to inspect station" }),
          ),
        );
      }
    }

    async function loadSelectedRun() {
      if (floorPollTimer) {
        clearTimeout(floorPollTimer);
        floorPollTimer = null;
      }
      const rid = runSel.value;
      if (!rid) {
        activeRun = null;
        if (floorStageApi) floorStageApi.update(viewState.editingDefn || defn, null, { autoDemo: true });
        paintSide();
        return;
      }
      try {
        const res = await AW.request("factory-run-get", { run_id: rid });
        activeRun = res.run || res;
        viewState.selectedRunId = rid;
        if (floorStageApi) floorStageApi.update((activeRun && activeRun.definition) || viewState.editingDefn || defn, activeRun);
        paintSide();
        if (activeRun && (activeRun.status === "running" || activeRun.status === "queued" || activeRun.status === "waiting-approval")) {
          floorPollTimer = setTimeout(loadSelectedRun, 1500);
        }
      } catch (thrown) {
        ui.toast(AW.asError(thrown).message, { kind: "danger" });
      }
    }

    facSel.addEventListener("change", async () => {
      const loaded = await ensureLoadedFactory(facSel.value);
      if (loaded) {
        runSel.value = "";
        activeRun = null;
        selectedNodeId = null;
        if (floorStageApi) floorStageApi.update(loaded, null, { autoDemo: true });
        paintSide();
      }
    });
    runSel.addEventListener("change", () => loadSelectedRun());

    floorStageApi = AW.factoryFloor({
      fullStage: true,
      extraControls: [facSel, runSel, runNowBtn, toggleSideBtn],
      onSelectNode(nodeId) {
        selectedNodeId = nodeId;
        paintSide();
      },
    });

    shell.append(floorStageApi.el, side);
    loadSelectedRun();
    return shell;
  }

  function renderRunsTab() {
    cleanupDynamic();
    runMonitorApi = AW.factoryRun({
      onChanged: () => refreshAll(),
      onExpandFloor(rid) {
        if (rid) viewState.selectedRunId = rid;
        switchTab("floor");
      },
    });
    const sidebar = el("div", { class: "fxr-sidebar" });
    if (!viewState.runs.length) {
      sidebar.append(ui.empty("No runs yet for this project."));
    } else {
      if (!viewState.selectedRunId || !viewState.runs.some((r) => r.id === viewState.selectedRunId)) {
        const waiting = viewState.runs.find((r) => r.status === "waiting-approval");
        viewState.selectedRunId = (waiting || viewState.runs[0]).id;
      }
      for (const r of viewState.runs) {
        const item = el(
          "button",
          {
            type: "button",
            class: "fxr-run-item" + (r.status === "waiting-approval" ? " waiting" : ""),
            attrs: { "aria-current": r.id === viewState.selectedRunId ? "true" : undefined },
            on: {
              click() {
                viewState.selectedRunId = r.id;
                paintTab();
              },
            },
          },
          el("div", { class: "fxr-run-item-top" }, el("span", { text: r.factory_name || r.factory_id }), ui.chip(r.status, r.status === "succeeded" ? "ok" : r.status === "waiting-approval" ? "warn" : r.status === "failed" ? "danger" : undefined)),
          el("span", { class: "fxr-run-item-sub mono", text: r.id }),
        );
        sidebar.append(item);
      }
    }
    runMonitorApi.open(viewState.selectedRunId);
    return el("div", { class: "fxr-layout" }, sidebar, runMonitorApi.el);
  }

  function renderBenchTab() {
    const host = el("div", { class: "fx-stack" });
    const resultHost = el("div", { class: "fx-stack" });

    async function loadLatest() {
      try {
        const res = await AW.request("factory-bench-read");
        const data = res.result || res;
        paintBench(data);
      } catch {
        resultHost.replaceChildren(ui.empty("No factory benchmark results yet."));
      }
    }

    function paintBench(data) {
      resultHost.replaceChildren();
      if (!data || data.schema !== "factory-bench@1") {
        resultHost.append(ui.empty("Run the factory benchmark to verify security gates, graph validation, worktree isolation and approval flows."));
        return;
      }
      const sum = data.summary || {};
      const g = sum.gates || {};
      const v = sum.validate || {};
      const r = sum.runs || {};
      const secs = (data.meta && data.meta.seconds) || 0;
      const stats = el(
        "div",
        { class: "fx-bench-grid" },
        el("div", { class: "fx-stat" }, el("span", { class: "fx-stat-label", text: "Overall" }), el("span", { class: "fx-stat-val", text: sum.passed ? "Passed" : "Needs attention" })),
        el("div", { class: "fx-stat" }, el("span", { class: "fx-stat-label", text: "Security gate" }), el("span", { class: "fx-stat-val", text: ((g.caught || 0) + (g.flagged || 0) + (g.warned || 0)) + " / " + (g.bad || 0) + " bad caught" })),
        el("div", { class: "fx-stat" }, el("span", { class: "fx-stat-label", text: "Validator" }), el("span", { class: "fx-stat-val", text: (v.ok || 0) + " / " + (v.total || 0) })),
        el("div", { class: "fx-stat" }, el("span", { class: "fx-stat-label", text: "Sample runs (" + (data.harness || "mock") + ")" }), el("span", { class: "fx-stat-val", text: (r.passed || 0) + " / " + (r.total || 0) + " · " + AW.fmt.duration(secs) })),
      );
      const list = el("div", { class: "fxr-steps" });
      const GOOD = new Set(["caught", "flagged", "clean", "held", "ok", "passed"]);
      for (const [stageLabel, rows] of [
        ["Sample run", data.runs || []],
        ["Security gate", data.gates || []],
        ["Validation", data.validate || []],
      ]) {
        for (const row of rows) {
          const ok = GOOD.has(row.outcome);
          list.append(
            el(
              "div",
              { class: "fxr-step" },
              el("div", { class: "fxr-step-head" }, el("span", { class: "fxr-step-title" }, ui.mark(ok ? "ok" : "down"), stageLabel + ": " + (row.label || row.id)), ui.chip(row.outcome || (ok ? "ok" : "fail"), ok ? "ok" : "danger")),
              el("span", { class: "hint", text: row.reason || (row.ms !== undefined ? row.ms + " ms" : "") }),
            ),
          );
        }
      }
      resultHost.append(stats, list);
    }

    const harnessSel = el("select");
    for (const h of ["mock", "claude", "codex", "omp", "opencode"]) harnessSel.append(el("option", { value: h, text: h }));

    const runBtn = ui.button("Run benchmark", {
      kind: "primary",
      pending: "Running…",
      async onClick() {
        try {
          const handle = await AW.jobs.run("factory-bench-run", { options: { harness: harnessSel.value } }, { title: "Factory benchmark" });
          const res = await handle.done;
          paintBench(res && (res.result || res));
          ui.toast("Factory benchmark finished.", { kind: "ok" });
        } catch (thrown) {
          ui.toast(AW.asError(thrown).message, { kind: "danger" });
        }
      },
    });

    const panel = ui.panel("Software Factory Benchmark");
    panel.body.append(el("div", { class: "actions" }, harnessSel, runBtn), resultHost);
    host.append(panel.el);
    loadLatest();
    return host;
  }

  async function switchTab(nextTab) {
    viewState.tab = nextTab;
    for (const btn of parts.tabs.querySelectorAll(".tab")) {
      const on = btn.dataset.tab === nextTab;
      btn.setAttribute("aria-selected", String(on));
      btn.tabIndex = on ? 0 : -1;
    }
    if ((nextTab === "editor" || nextTab === "floor") && !viewState.editingDefn && viewState.factories.length) {
      await ensureLoadedFactory(viewState.factories[0].id);
    }
    paintTab();
  }

  function paintTab() {
    if (!parts) return;
    if (viewState.tab !== "runs" && viewState.tab !== "floor") cleanupDynamic();
    const isFull = viewState.tab === "editor" || viewState.tab === "floor";
    parts.content.classList.toggle("fx-fullbleed", isFull);
    if (viewState.tab === "factories") parts.content.replaceChildren(renderFactoriesTab());
    else if (viewState.tab === "editor") parts.content.replaceChildren(renderEditorTab());
    else if (viewState.tab === "floor") parts.content.replaceChildren(renderFloorTab());
    else if (viewState.tab === "runs") parts.content.replaceChildren(renderRunsTab());
    else if (viewState.tab === "bench") parts.content.replaceChildren(renderBenchTab());
  }

  function mount(root) {
    const watcher = el("div", { class: "fx-watcher" });
    const tabs = el(
      "div",
      { class: "tabs", role: "tablist", attrs: { "aria-label": "Factory sections" } },
      [
        ["factories", "Factories"],
        ["editor", "Canvas editor"],
        ["floor", "2.5D Floor"],
        ["runs", "Live runs"],
        ["bench", "Benchmarks"],
      ].map(([id, label]) =>
        el("button", {
          type: "button",
          class: "tab",
          role: "tab",
          text: label,
          data: { tab: id },
          attrs: { "aria-selected": String(id === viewState.tab) },
          on: { click: () => switchTab(id) },
        }),
      ),
    );
    const content = el("div", { class: "fx-content" });
    const topbar = el(
      "div",
      { class: "fx-topbar" },
      el("div", { class: "fx-topbar-left" }, el("h1", { class: "fx-title", id: "factory-title", tabindex: -1, text: "Factory" }), tabs),
      el(
        "div",
        { class: "fx-topbar-right" },
        watcher,
        ui.button("Setup wizard", {
          small: true,
          kind: "primary",
          onClick: () =>
            viewState.project
              ? AW.factoryWizard.open({
                  project: viewState.project,
                  onCreated: (id) => {
                    refreshAll().then(() => id && openInEditor(id));
                  },
                })
              : ui.toast("Choose a project folder first.", { kind: "warn" }),
        }),
        ui.button("New blank", {
          small: true,
          icon: "plus",
          onClick: () => {
            viewState.editingId = null;
            viewState.editingDefn = fm.blankFactory("my-factory", "My factory");
            viewState.editingSha = "";
            switchTab("editor");
          },
        }),
      ),
    );
    root.replaceChildren(topbar, content);
    parts = { watcher, tabs, content };
  }

  AW.router.register("factory", {
    title: "Factory",
    mount,
    async show(params) {
      if (params && params.tab) viewState.tab = params.tab;
      if (params && params.run_id) {
        viewState.selectedRunId = params.run_id;
        viewState.tab = "runs";
      }
      if (!unsubFolder) unsubFolder = AW.store.on("folder", () => refreshAll());
      await refreshAll();
    },
    hide() {
      cleanupDynamic();
    },
  });
})();
