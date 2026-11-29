// Interactive n8n-style Factory node-graph canvas: pan/zoom, draggable nodes, bezier edges, live port wiring and minimap.
(function () {
  "use strict";
  const AW = (window.AW = window.AW || {});
  const el = AW.el;
  const ui = AW.ui;
  const fm = AW.factoryModel;
  const SVG = "http://www.w3.org/2000/svg";
  const SVG_OFFSET = 2000;

  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v !== undefined && v !== null) node.setAttribute(k, String(v));
    }
    return node;
  }

  function bezierPath(x1, y1, x2, y2, loop) {
    const ox1 = x1 + SVG_OFFSET;
    const oy1 = y1 + SVG_OFFSET;
    const ox2 = x2 + SVG_OFFSET;
    const oy2 = y2 + SVG_OFFSET;
    if (loop) {
      const drop = Math.max(85, Math.abs(ox1 - ox2) * 0.25);
      const low = Math.max(oy1, oy2) + drop;
      return `M ${ox1} ${oy1} C ${ox1 + 80} ${low}, ${ox2 - 80} ${low}, ${ox2} ${oy2}`;
    }
    const dx = Math.max(64, Math.abs(ox2 - ox1) * 0.45);
    return `M ${ox1} ${oy1} C ${ox1 + dx} ${oy1}, ${ox2 - dx} ${oy2}, ${ox2} ${oy2}`;
  }

  AW.factoryCanvas = function ({ catalog, factories = [], onPickFactory, onToggleInspector, onChange, onSelect, onSave, onRun, onValidate }) {
    const typesById = new Map((catalog && catalog.node_types ? catalog.node_types : []).map((t) => [t.type, t]));
    let defn = fm.blankFactory();
    let issues = [];
    let selected = { kind: "factory", id: null };
    let pan = { x: 40, y: 40, zoom: 1 };
    let draggingNode = null;
    let panning = null;
    let wiring = null;
    let draftPath = null;
    let inspectorOpen = true;
    const history = fm.createHistory(defn);

    const viewport = el("div", { class: "fxc-viewport", tabindex: 0, attrs: { "aria-label": "Factory graph canvas" } });
    const world = el("div", { class: "fxc-world" });
    const svg = svgEl("svg", { class: "fxc-svg" });
    const nodesLayer = el("div");
    const minimap = el("div", { class: "fxc-minimap", attrs: { "aria-hidden": "true" } });
    world.append(svg, nodesLayer);
    viewport.append(world, minimap);

    let picker = null;
    if (factories.length && onPickFactory) {
      picker = el("select", { class: "fxc-picker", attrs: { "aria-label": "Switch factory" } });
      for (const f of factories) {
        picker.append(el("option", { value: f.id, text: f.name || f.id }));
      }
      picker.addEventListener("change", () => onPickFactory(picker.value));
    }

    const addBtn = ui.button("Add step", {
      small: true,
      icon: "plus",
      onClick: () => openPalette(addBtn),
    });
    const layoutBtn = ui.button("Auto-layout", {
      small: true,
      onClick() {
        commit(fm.autoLayout(defn));
        fitView();
      },
    });
    const undoBtn = ui.button("Undo", {
      small: true,
      onClick() {
        const prev = history.undo();
        if (prev) {
          defn = prev;
          render();
          onChange && onChange(defn);
        }
      },
    });
    const redoBtn = ui.button("Redo", {
      small: true,
      onClick() {
        const next = history.redo();
        if (next) {
          defn = next;
          render();
          onChange && onChange(defn);
        }
      },
    });
    const zoomReadout = el("span", { class: "fxc-zoom-readout", text: "100%" });
    const zoomOutBtn = ui.button("−", { small: true, title: "Zoom out", onClick: () => setZoom(pan.zoom * 0.85) });
    const zoomFitBtn = ui.button("Fit", { small: true, title: "Fit graph", onClick: () => fitView() });
    const zoomInBtn = ui.button("+", { small: true, title: "Zoom in", onClick: () => setZoom(pan.zoom * 1.15) });
    const inspBtn = onToggleInspector
      ? ui.button("Panel", {
          small: true,
          title: "Show or hide right inspector panel",
          onClick() {
            inspectorOpen = !inspectorOpen;
            onToggleInspector(inspectorOpen);
            requestAnimationFrame(fitView);
          },
        })
      : null;
    const validateBtn = ui.button("Check", { small: true, onClick: () => onValidate && onValidate(defn) });
    const saveBtn = ui.button("Save", { small: true, kind: "primary", onClick: () => onSave && onSave(defn) });
    const runBtn = ui.button("Run", { small: true, onClick: () => onRun && onRun(defn) });

    const toolbar = el(
      "div",
      { class: "fxc-toolbar" },
      el("div", { class: "fxc-toolbar-group" }, picker, addBtn, layoutBtn, undoBtn, redoBtn),
      el("div", { class: "fxc-toolbar-group" }, zoomOutBtn, zoomReadout, zoomInBtn, zoomFitBtn, inspBtn, validateBtn, saveBtn, runBtn),
    );
    const root = el("div", { class: "fxc-stage-wrap" }, toolbar, viewport);

    function openPalette(anchor) {
      ui.popover(
        anchor,
        (pop, close) => {
          const list = el("div", { class: "fxc-palette-grid" });
          const groups = ["Triggers", "Agents", "Checks", "Gates", "Outputs"];
          for (const group of groups) {
            const items = [...typesById.values()].filter((t) => t.group === group);
            if (!items.length) continue;
            list.append(el("h3", { class: "group-label", text: group }));
            for (const spec of items) {
              const btn = el(
                "button",
                {
                  type: "button",
                  class: "fxc-palette-item",
                  on: {
                    click() {
                      const rect = viewport.getBoundingClientRect();
                      const cx = (rect.width / 2 - pan.x) / pan.zoom - fm.NODE_W / 2;
                      const cy = (rect.height / 2 - pan.y) / pan.zoom - fm.NODE_H / 2;
                      const added = fm.addNode(defn, spec, { x: cx, y: cy });
                      commit(added.defn);
                      select({ kind: "node", id: added.node.id });
                      close(true);
                    },
                  },
                },
                el("strong", { text: spec.label }),
                el("span", { class: "hint", text: spec.summary }),
              );
              list.append(btn);
            }
          }
          pop.append(list);
        },
        { width: 340, label: "Add step" },
      );
    }

    function applyTransform() {
      world.style.transform = `translate(${pan.x}px, ${pan.y}px) scale(${pan.zoom})`;
      zoomReadout.textContent = Math.round(pan.zoom * 100) + "%";
    }

    function setZoom(z) {
      pan.zoom = Math.max(0.35, Math.min(1.75, z));
      applyTransform();
    }

    function fitView() {
      const nodes = defn.nodes || [];
      if (!nodes.length) {
        pan = { x: 40, y: 40, zoom: 1 };
        applyTransform();
        return;
      }
      const rect = viewport.getBoundingClientRect();
      const vw = Math.max(320, rect.width || 680);
      const vh = Math.max(240, rect.height || 440);
      let minX = Infinity,
        minY = Infinity,
        maxX = -Infinity,
        maxY = -Infinity;
      for (const n of nodes) {
        minX = Math.min(minX, n.x || 0);
        minY = Math.min(minY, n.y || 0);
        maxX = Math.max(maxX, (n.x || 0) + fm.NODE_W);
        maxY = Math.max(maxY, (n.y || 0) + fm.NODE_H);
      }
      const pad = 44;
      const bw = Math.max(200, maxX - minX + pad * 2);
      const bh = Math.max(120, maxY - minY + pad * 2);
      const zoom = Math.max(0.28, Math.min(1.08, Math.min(vw / bw, vh / bh)));
      pan.zoom = zoom;
      pan.x = (vw - (maxX - minX) * zoom) / 2 - minX * zoom;
      pan.y = (vh - (maxY - minY) * zoom) / 2 - minY * zoom;
      applyTransform();
    }

    function select(next) {
      selected = next || { kind: "factory", id: null };
      render();
      onSelect && onSelect(selected);
    }

    function commit(nextDefn, recordHistory = true) {
      defn = nextDefn;
      if (recordHistory) history.push(defn);
      render();
      onChange && onChange(defn);
    }

    function toWorld(clientX, clientY) {
      const rect = viewport.getBoundingClientRect();
      return {
        x: (clientX - rect.left - pan.x) / pan.zoom,
        y: (clientY - rect.top - pan.y) / pan.zoom,
      };
    }

    function renderEdges() {
      svg.replaceChildren();
      const nodesById = new Map((defn.nodes || []).map((n) => [n.id, n]));
      for (const edge of defn.edges || []) {
        const src = nodesById.get(edge.from);
        const dst = nodesById.get(edge.to);
        if (!src || !dst) continue;
        const pSrc = fm.portPositions(src, typesById.get(src.type)).out[edge.from_port] || {
          x: (src.x || 0) + fm.NODE_W,
          y: (src.y || 0) + fm.NODE_H / 2,
        };
        const pDst = fm.portPositions(dst, typesById.get(dst.type)).in[edge.to_port] || {
          x: dst.x || 0,
          y: (dst.y || 0) + fm.NODE_H / 2,
        };
        const d = bezierPath(pSrc.x, pSrc.y, pDst.x, pDst.y, edge.loop);
        const isSel = selected.kind === "edge" && selected.id === edge.id;
        const path = svgEl("path", {
          d,
          class: "fxc-edge" + (edge.loop ? " loop" : "") + (isSel ? " selected" : ""),
        });
        const hit = svgEl("path", { d, class: "fxc-edge-hit" });
        hit.addEventListener("pointerdown", (ev) => {
          ev.stopPropagation();
          select({ kind: "edge", id: edge.id });
        });
        svg.append(path, hit);
        if (edge.loop || (edge.from_port && edge.from_port !== "out")) {
          const mx = (pSrc.x + pDst.x) / 2 + SVG_OFFSET;
          const my = (pSrc.y + pDst.y) / 2 + SVG_OFFSET + (edge.loop ? 64 : -8);
          const lbl = svgEl("text", { x: mx, y: my, class: "fxc-edge-label", "text-anchor": "middle" });
          lbl.textContent = (edge.from_port !== "out" ? edge.from_port : "") + (edge.loop ? " (loop)" : "");
          svg.append(lbl);
        }
      }
      if (draftPath) svg.append(draftPath);
    }

    function renderMinimap() {
      minimap.replaceChildren();
      const nodes = defn.nodes || [];
      if (!nodes.length) return;
      let minX = Infinity,
        minY = Infinity,
        maxX = -Infinity,
        maxY = -Infinity;
      for (const n of nodes) {
        minX = Math.min(minX, n.x || 0);
        minY = Math.min(minY, n.y || 0);
        maxX = Math.max(maxX, (n.x || 0) + fm.NODE_W);
        maxY = Math.max(maxY, (n.y || 0) + fm.NODE_H);
      }
      const w = Math.max(200, maxX - minX);
      const h = Math.max(120, maxY - minY);
      const scale = Math.min(134 / w, 76 / h);
      for (const n of nodes) {
        const box = el("div", {
          class: "fxc-minimap-node" + (selected.kind === "node" && selected.id === n.id ? " selected" : ""),
        });
        box.style.left = Math.round(8 + ((n.x || 0) - minX) * scale) + "px";
        box.style.top = Math.round(8 + ((n.y || 0) - minY) * scale) + "px";
        box.style.width = Math.max(8, Math.round(fm.NODE_W * scale)) + "px";
        box.style.height = Math.max(5, Math.round(fm.NODE_H * scale)) + "px";
        minimap.append(box);
      }
    }

    function render() {
      undoBtn.disabled = !history.canUndo();
      redoBtn.disabled = !history.canRedo();
      applyTransform();
      renderEdges();
      nodesLayer.replaceChildren();
      const indexed = fm.indexIssues(issues);

      for (const node of defn.nodes || []) {
        const spec = typesById.get(node.type) || { label: node.type, group: "Agents", ports: { in: ["in"], out: ["out"] } };
        const nodeIssues = indexed.byNode.get(node.id) || [];
        const hasErr = nodeIssues.some((i) => i.level === "error");
        const hasWarn = !hasErr && nodeIssues.some((i) => i.level === "warning");
        const isSel = selected.kind === "node" && selected.id === node.id;

        const badges = el("div", { class: "fxc-node-badges" });
        if (spec.untrusted) badges.append(ui.chip("Untrusted", "warn"));
        if (node.type === "agent" && node.config) {
          badges.append(ui.chip(node.config.harness || "omp"));
          badges.append(ui.chip(node.config.access === "write" ? "Writes" : "Read-only", node.config.access === "write" ? "warn" : undefined));
          if (node.config.use_plugins) badges.append(ui.chip("Plugins", "ok"));
        }
        if (node.type === "council" && node.config && Array.isArray(node.config.members)) {
          badges.append(ui.chip(node.config.members.length + " reviewers"));
        }
        if (hasErr) badges.append(ui.chip("Error", "danger"));
        else if (hasWarn) badges.append(ui.chip("Warning", "warn"));

        const card = el(
          "div",
          {
            class: "fxc-node" + (isSel ? " selected" : "") + (hasErr ? " has-error" : hasWarn ? " has-warn" : ""),
            data: { nodeId: node.id, group: spec.group || "Agents" },
          },
          el("div", { class: "fxc-node-bar" }),
          el(
            "div",
            { class: "fxc-node-head" },
            el("span", { class: "fxc-node-title", text: node.name || spec.label }),
          ),
          el("span", { class: "fxc-node-type", text: spec.label }),
          badges,
        );
        card.style.left = (node.x || 0) + "px";
        card.style.top = (node.y || 0) + "px";

        card.addEventListener("pointerdown", (ev) => {
          if (ev.target.closest(".fxc-port")) return;
          ev.stopPropagation();
          select({ kind: "node", id: node.id });
          const pt = toWorld(ev.clientX, ev.clientY);
          draggingNode = { id: node.id, dx: pt.x - (node.x || 0), dy: pt.y - (node.y || 0), moved: false };
          viewport.setPointerCapture(ev.pointerId);
        });

        const ins = (spec.ports && spec.ports.in) || [];
        for (const pName of ins) {
          const portBtn = el("button", {
            type: "button",
            class: "fxc-port in",
            title: "Input: " + pName,
            data: { portKind: "in", nodeId: node.id, portName: pName },
          });
          card.append(portBtn);
        }

        const outs = (spec.ports && spec.ports.out) || [];
        outs.forEach((pName, idx) => {
          const pct = Math.round(((idx + 1) / (outs.length + 1)) * 100);
          const portBtn = el("button", {
            type: "button",
            class: "fxc-port out " + pName,
            title: "Drag from " + pName + " to connect",
            data: { portKind: "out", nodeId: node.id, portName: pName },
          });
          portBtn.style.top = pct + "%";
          portBtn.style.marginTop = "-7px";
          portBtn.addEventListener("pointerdown", (ev) => {
            ev.stopPropagation();
            const pos = fm.portPositions(node, spec).out[pName];
            wiring = { from: node.id, from_port: pName, startX: pos.x, startY: pos.y };
            draftPath = svgEl("path", { class: "fxc-edge draft", d: bezierPath(pos.x, pos.y, pos.x, pos.y, false) });
            svg.append(draftPath);
            viewport.setPointerCapture(ev.pointerId);
          });
          card.append(portBtn);
          if (outs.length > 1) {
            const tag = el("span", { class: "fxc-port-tag", text: (spec.port_labels && spec.port_labels[pName]) || pName });
            tag.style.top = pct + "%";
            card.append(tag);
          }
        });

        nodesLayer.append(card);
      }
      renderMinimap();
    }

    viewport.addEventListener("pointerdown", (ev) => {
      if (ev.target.closest(".fxc-node")) return;
      select({ kind: "factory", id: null });
      panning = { startX: ev.clientX - pan.x, startY: ev.clientY - pan.y };
      viewport.classList.add("panning");
      viewport.setPointerCapture(ev.pointerId);
    });

    viewport.addEventListener("pointermove", (ev) => {
      if (draggingNode) {
        const pt = toWorld(ev.clientX, ev.clientY);
        const node = (defn.nodes || []).find((n) => n.id === draggingNode.id);
        if (node) {
          node.x = fm.snap(pt.x - draggingNode.dx);
          node.y = fm.snap(pt.y - draggingNode.dy);
          draggingNode.moved = true;
          const domNode = nodesLayer.querySelector(`.fxc-node[data-node-id="${node.id}"]`);
          if (domNode) {
            domNode.style.left = node.x + "px";
            domNode.style.top = node.y + "px";
          }
          renderEdges();
          renderMinimap();
        }
      } else if (panning) {
        pan.x = ev.clientX - panning.startX;
        pan.y = ev.clientY - panning.startY;
        applyTransform();
      } else if (wiring && draftPath) {
        const pt = toWorld(ev.clientX, ev.clientY);
        draftPath.setAttribute("d", bezierPath(wiring.startX, wiring.startY, pt.x, pt.y, false));
      }
    });

    viewport.addEventListener("pointerup", (ev) => {
      if (draggingNode) {
        if (draggingNode.moved) commit(fm.clone(defn), true);
        draggingNode = null;
      }
      if (panning) {
        panning = null;
        viewport.classList.remove("panning");
      }
      if (wiring) {
        const hit = document.elementFromPoint(ev.clientX, ev.clientY);
        const port = hit && hit.closest ? hit.closest(".fxc-port.in") : null;
        const targetNode = port ? port.dataset.nodeId : hit && hit.closest && hit.closest(".fxc-node") ? hit.closest(".fxc-node").dataset.nodeId : null;
        const targetPort = port ? port.dataset.portName : "in";
        if (targetNode && targetNode !== wiring.from) {
          const added = fm.addEdge(defn, wiring.from, wiring.from_port, targetNode, targetPort, false);
          if (added) {
            commit(added.defn);
            select({ kind: "edge", id: added.edge.id });
          }
        }
        if (draftPath) draftPath.remove();
        draftPath = null;
        wiring = null;
        renderEdges();
      }
    });

    viewport.addEventListener(
      "wheel",
      (ev) => {
        ev.preventDefault();
        const factor = ev.deltaY > 0 ? 0.92 : 1.08;
        setZoom(pan.zoom * factor);
      },
      { passive: false },
    );

    viewport.addEventListener("keydown", (ev) => {
      if (ev.key === "Delete" || ev.key === "Backspace") {
        if (selected.kind === "node" && selected.id) {
          ev.preventDefault();
          commit(fm.removeNode(defn, selected.id));
          select({ kind: "factory", id: null });
        } else if (selected.kind === "edge" && selected.id) {
          ev.preventDefault();
          commit(fm.removeEdge(defn, selected.id));
          select({ kind: "factory", id: null });
        }
      }
    });

    return {
      el: root,
      load(nextDefn, { fit = true } = {}) {
        defn = fm.clone(nextDefn);
        history.reset(defn);
        selected = { kind: "factory", id: null };
        if (picker && defn.id) picker.value = defn.id;
        render();
        if (fit) requestAnimationFrame(fitView);
      },
      update(nextDefn, { record = true } = {}) {
        commit(fm.clone(nextDefn), record);
      },
      setIssues(nextIssues) {
        issues = Array.isArray(nextIssues) ? nextIssues : [];
        render();
      },
      select,
      getDefn: () => fm.clone(defn),
      fitView,
    };
  };
})();
