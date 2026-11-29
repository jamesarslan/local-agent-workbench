// Live Factory run monitor: animated isometric floor, human approval panel bound to diff SHA, step outputs and event log.
(function () {
  "use strict";
  const AW = (window.AW = window.AW || {});
  const el = AW.el;
  const ui = AW.ui;

  const STATUS_MARK = {
    queued: "busy",
    running: "busy",
    "waiting-approval": "warn",
    succeeded: "ok",
    failed: "down",
    cancelled: "idle",
    rejected: "warn",
  };
  const ACTIVE_STATES = new Set(["queued", "running", "waiting-approval"]);

  AW.factoryRun = function ({ onChanged, onExpandFloor } = {}) {
    const root = el("div", { class: "fxr-detail" });
    let runId = null;
    let runData = null;
    let events = [];
    let nextOffset = 0;
    let selectedNodeId = null;
    let timer = null;
    let alive = true;

    const floor = AW.factoryFloor({
      extraControls: onExpandFloor
        ? [ui.button("Full 2.5D view", { small: true, onClick: () => onExpandFloor(runId) })]
        : [],
      onSelectNode(nodeId) {
        selectedNodeId = nodeId;
        floor.setSelected(nodeId);
        paintSteps();
      },
    });

    const headerHost = el("div");
    const approvalHost = el("div");
    const stepsHost = el("div", { class: "fxr-steps" });
    const eventsHost = el("div", { class: "fxr-events" });
    const eventsPanel = ui.panel("Event stream", { collapsible: true });
    eventsPanel.body.append(eventsHost);

    root.append(headerHost, floor.el, approvalHost, stepsHost, eventsPanel.el);

    function stopPoll() {
      if (timer) clearTimeout(timer);
      timer = null;
    }

    function paintHeader() {
      headerHost.replaceChildren();
      if (!runData) return;
      const status = runData.status || "queued";
      const actions = [];
      if (ACTIVE_STATES.has(status)) {
        actions.push(
          ui.button("Cancel run", {
            small: true,
            kind: "danger",
            async onClick() {
              await AW.request("factory-run-cancel", { run_id: runId });
              ui.toast("Cancel requested.", { kind: "ok" });
              pollOnce();
            },
          }),
        );
      }
      if (runData.stale) {
        actions.push(
          ui.button("Resume interrupted run", {
            small: true,
            kind: "primary",
            async onClick() {
              await AW.request("factory-run-resume", { run_id: runId });
              ui.toast("Run resumed.", { kind: "ok" });
              pollOnce();
            },
          }),
        );
      }

      headerHost.append(
        el(
          "div",
          { class: "fxr-header" },
          el(
            "div",
            { class: "fxr-header-main" },
            el("h2", { class: "fxr-header-title" }, ui.mark(STATUS_MARK[status] || "idle"), runData.factory_name || runData.factory_id || runId, ui.chip(status)),
            el("span", { class: "hint mono", text: "Run " + runId + (runData.summary ? " · " + runData.summary : "") }),
          ),
          el("div", { class: "actions" }, actions),
        ),
      );
    }

    function paintApproval() {
      approvalHost.replaceChildren();
      if (!runData || runData.status !== "waiting-approval" || !runData.approval) return;
      const app = runData.approval;
      const errors = el("div", { class: "adv-errors" });
      const noteIn = el("textarea", {
        attrs: { rows: 2, placeholder: "Optional review note recorded with your decision…" },
      });

      const statsText = app.stats
        ? (app.files ? app.files.length : 0) + " file(s) · +" + (app.stats.added || 0) + " / −" + (app.stats.removed || 0)
        : "Pending outputs";

      const outputsBox = el("div", { class: "fxr-outputs" });
      for (const out of app.outputs || []) {
        outputsBox.append(
          el(
            "div",
            { class: "fxr-output-card" },
            el("strong", { text: out.kind + (out.path ? " · " + out.path : out.target && out.target.target ? " · " + out.target.target : "") }),
            el("pre", { class: "fx-wiz-preview", text: out.preview || "" }),
          ),
        );
      }
      if (app.diff_preview || app.diff) {
        outputsBox.append(ui.diff(app.diff_preview || app.diff));
      } else if (app.files && app.files.length) {
        outputsBox.append(el("p", { class: "hint mono", text: "Changed files: " + app.files.join(", ") }));
      }

      async function sendDecision(decision) {
        ui.clearError(errors);
        try {
          await AW.request("factory-run-decide", {
            run_id: runId,
            digest: app.digest,
            decision,
            note: noteIn.value.trim(),
          });
          ui.toast(decision === "approve" ? "Approved — continuing run." : "Rejected.", { kind: decision === "approve" ? "ok" : "warn" });
          pollOnce();
          onChanged && onChanged();
        } catch (thrown) {
          ui.showError(errors, thrown);
        }
      }

      approvalHost.append(
        el(
          "section",
          { class: "fxr-approval", attrs: { "aria-label": "Human approval gate" } },
          el(
            "div",
            { class: "fxr-approval-head" },
            el("h3", { class: "fxr-approval-title", text: app.message || "Approval required before writing" }),
            ui.chip(statsText, "warn"),
          ),
          el("span", { class: "fxr-digest", text: "Bound to change SHA-256: " + (app.digest || "") }),
          outputsBox,
          ui.field("Review note (optional)", noteIn).el,
          errors,
          el(
            "div",
            { class: "actions" },
            ui.button("Approve & continue", { kind: "primary", pending: "Approving…", onClick: () => sendDecision("approve") }),
            ui.button("Reject", { kind: "danger", pending: "Rejecting…", onClick: () => sendDecision("reject") }),
          ),
        ),
      );
    }

    function paintSteps() {
      stepsHost.replaceChildren();
      if (!runData) return;
      const defnNodes = (runData.definition && runData.definition.nodes) || [];
      const states = runData.nodes || {};
      for (const node of defnNodes) {
        const st = states[node.id];
        const mark = !st ? "idle" : st.status === "failed" || st.port === "fail" || st.port === "rejected" ? "down" : st.status === "ok" ? "ok" : "busy";
        const card = el(
          "div",
          { class: "fxr-step" + (selectedNodeId === node.id ? " selected" : "") },
          el(
            "div",
            { class: "fxr-step-head" },
            el("span", { class: "fxr-step-title" }, ui.mark(mark), node.name || node.id, ui.chip(node.type)),
            st && st.duration_s !== undefined ? el("span", { class: "hint", text: AW.fmt.duration(st.duration_s) }) : null,
          ),
          el("p", { class: "hint", text: (st && st.summary) || "Waiting to run" }),
        );
        if (st && st.text) {
          card.append(el("details", { attrs: { open: selectedNodeId === node.id } }, el("summary", { text: "Step output" }), el("pre", { class: "fx-wiz-preview", text: st.text })));
        }
        if (st && Array.isArray(st.findings) && st.findings.length) {
          const list = el("div", { class: "fxc-issues" });
          for (const f of st.findings) {
            list.append(
              el("div", {
                class: "fxc-issue " + (f.severity === "block" ? "error" : "warning"),
                text: "[" + f.rule + "] " + (f.path ? f.path + (f.line ? ":" + f.line : "") + " — " : "") + f.message,
              }),
            );
          }
          card.append(list);
        }
        if (st && Array.isArray(st.votes) && st.votes.length) {
          card.append(
            el(
              "div",
              { class: "fx-card-meta" },
              st.votes.map((v) => ui.chip((v.role || "Reviewer") + ": " + v.vote, v.vote === "pass" ? "ok" : "danger")),
            ),
          );
        }
        stepsHost.append(card);
      }
    }

    function paintEvents() {
      eventsHost.replaceChildren();
      if (!events.length) {
        eventsHost.append(el("span", { class: "fxr-event-line", text: "No events recorded yet." }));
        return;
      }
      for (const ev of events.slice(-120)) {
        const line = `#${ev.seq} [${ev.type}]${ev.node ? " (" + ev.node + ")" : ""} ${ev.message || (ev.data && ev.data.summary) || ""}`;
        eventsHost.append(el("div", { class: "fxr-event-line", text: line }));
      }
      eventsHost.scrollTop = eventsHost.scrollHeight;
    }

    async function pollOnce() {
      if (!alive || !runId) return;
      try {
        const [getRes, evRes] = await Promise.all([
          AW.request("factory-run-get", { run_id: runId }),
          AW.request("factory-run-read", { run_id: runId, offset: nextOffset, limit: 500 }),
        ]);
        if (!alive) return;
        runData = getRes.run || getRes;
        const incoming = Array.isArray(evRes.events) ? evRes.events : [];
        if (incoming.length) {
          events = events.concat(incoming);
          nextOffset = evRes.next || nextOffset;
        }
        paintHeader();
        floor.update(runData.definition, runData);
        paintApproval();
        paintSteps();
        paintEvents();
        if (ACTIVE_STATES.has(runData.status)) {
          stopPoll();
          timer = setTimeout(pollOnce, 1500);
        }
      } catch (thrown) {
        if (!alive) return;
        headerHost.replaceChildren(ui.errorNotice(thrown, { retry: pollOnce }));
      }
    }

    return {
      el: root,
      open(nextRunId) {
        stopPoll();
        runId = nextRunId;
        runData = null;
        events = [];
        nextOffset = 0;
        selectedNodeId = null;
        if (!runId) {
          headerHost.replaceChildren(ui.empty("Select a run from the list to watch the factory floor and review approvals."));
          approvalHost.replaceChildren();
          stepsHost.replaceChildren();
          eventsHost.replaceChildren();
          return;
        }
        pollOnce();
      },
      destroy() {
        alive = false;
        stopPoll();
        floor.destroy();
      },
    };
  };
})();
