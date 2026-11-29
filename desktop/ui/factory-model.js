// Client-side factory@1 graph model: defaults, node/edge editing, auto-layout, port geometry and undo/redo.
(function (root) {
  "use strict";
  const AW = (root.AW = root.AW || {});

  const NODE_W = 232;
  const NODE_H = 88;
  const GRID = 16;

  const clone = (value) => JSON.parse(JSON.stringify(value));
  const snap = (n) => Math.round((Number(n) || 0) / GRID) * GRID;

  function slugId(text) {
    const clean = String(text || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 48);
    return clean || "factory";
  }

  function nextId(existingIds, prefix) {
    const used = new Set(existingIds || []);
    let i = 1;
    while (used.has(prefix + i)) i += 1;
    return prefix + i;
  }

  function defaultConfig(typeSpec) {
    const out = {};
    for (const [key, field] of Object.entries((typeSpec && typeSpec.config) || {})) {
      out[key] = clone(field.default);
    }
    return out;
  }

  function blankFactory(id, name) {
    const cleanId = slugId(id || name || "new-factory");
    return {
      schema: "factory@1",
      id: cleanId,
      name: name || "New factory",
      description: "",
      enabled: false,
      limits: { max_iterations: 3, max_minutes: 30, max_runs_per_day: 20 },
      security: { rules_file: ".agent-workbench/factory-security.md" },
      nodes: [
        {
          id: "n1",
          type: "trigger.manual",
          name: "Start by hand",
          x: 80,
          y: 160,
          config: { input_prompt: "", input_required: false },
        },
        {
          id: "n2",
          type: "agent",
          name: "Inspect project",
          x: 384,
          y: 160,
          config: {
            harness: "omp",
            access: "read",
            role: "Reviewer",
            prompt: "Inspect the project and summarize findings.",
            max_turns: 20,
            timeout_minutes: 15,
            use_plugins: false,
            mock: {},
          },
        },
      ],
      edges: [{ id: "e1", from: "n1", from_port: "out", to: "n2", to_port: "in", loop: false }],
      notes: [],
    };
  }

  function addNode(defn, typeSpec, pos) {
    const next = clone(defn);
    const id = nextId(
      next.nodes.map((n) => n.id),
      "n",
    );
    const maxX = next.nodes.reduce((best, n) => Math.max(best, Number(n.x) || 0), 80);
    const x = snap(pos && pos.x !== undefined ? pos.x : maxX + 288);
    const y = snap(pos && pos.y !== undefined ? pos.y : 160);
    const node = {
      id,
      type: typeSpec.type,
      name: typeSpec.label || typeSpec.type,
      x,
      y,
      config: defaultConfig(typeSpec),
    };
    next.nodes.push(node);
    return { defn: next, node };
  }

  function removeNode(defn, nodeId) {
    const next = clone(defn);
    next.nodes = next.nodes.filter((n) => n.id !== nodeId);
    next.edges = next.edges.filter((e) => e.from !== nodeId && e.to !== nodeId);
    return next;
  }

  function addEdge(defn, fromId, fromPort, toId, toPort, loop = false) {
    if (!fromId || !toId || fromId === toId) return null;
    const exists = (defn.edges || []).some(
      (e) => e.from === fromId && e.from_port === fromPort && e.to === toId && e.to_port === (toPort || "in"),
    );
    if (exists) return null;
    const next = clone(defn);
    const id = nextId(
      next.edges.map((e) => e.id),
      "e",
    );
    const edge = {
      id,
      from: fromId,
      from_port: fromPort || "out",
      to: toId,
      to_port: toPort || "in",
      loop: Boolean(loop),
    };
    next.edges.push(edge);
    return { defn: next, edge };
  }

  function removeEdge(defn, edgeId) {
    const next = clone(defn);
    next.edges = next.edges.filter((e) => e.id !== edgeId);
    return next;
  }

  function portPositions(node, typeSpec) {
    const x = Number(node.x) || 0;
    const y = Number(node.y) || 0;
    const portsIn = (typeSpec && typeSpec.ports && typeSpec.ports.in) || (String(node.type).startsWith("trigger.") ? [] : ["in"]);
    const portsOut = (typeSpec && typeSpec.ports && typeSpec.ports.out) || ["out"];
    const ins = {};
    portsIn.forEach((p, idx) => {
      ins[p] = { x, y: y + (NODE_H * (idx + 1)) / (portsIn.length + 1) };
    });
    const outs = {};
    portsOut.forEach((p, idx) => {
      outs[p] = { x: x + NODE_W, y: y + (NODE_H * (idx + 1)) / (portsOut.length + 1) };
    });
    return { in: ins, out: outs };
  }

  function autoLayout(defn) {
    const next = clone(defn);
    const nodes = next.nodes || [];
    const edges = (next.edges || []).filter((e) => !e.loop);
    if (!nodes.length) return next;
    const indeg = new Map(nodes.map((n) => [n.id, 0]));
    const adj = new Map(nodes.map((n) => [n.id, []]));
    for (const e of edges) {
      if (adj.has(e.from) && indeg.has(e.to)) {
        adj.get(e.from).push(e.to);
        indeg.set(e.to, indeg.get(e.to) + 1);
      }
    }
    const rank = new Map();
    const queue = [];
    for (const n of nodes) {
      if (indeg.get(n.id) === 0 || String(n.type).startsWith("trigger.")) {
        rank.set(n.id, 0);
        queue.push(n.id);
      }
    }
    while (queue.length) {
      const cur = queue.shift();
      const r = rank.get(cur) || 0;
      for (const dst of adj.get(cur) || []) {
        const nextR = Math.max(rank.get(dst) || 0, r + 1);
        rank.set(dst, nextR);
        indeg.set(dst, indeg.get(dst) - 1);
        if (indeg.get(dst) <= 0) queue.push(dst);
      }
    }
    for (const n of nodes) if (!rank.has(n.id)) rank.set(n.id, 0);
    const cols = new Map();
    for (const n of nodes) {
      const col = rank.get(n.id) || 0;
      if (!cols.has(col)) cols.set(col, []);
      cols.get(col).push(n);
    }
    for (const [col, list] of cols) {
      list.forEach((node, row) => {
        node.x = snap(80 + col * 304);
        node.y = snap(96 + row * 144);
      });
    }
    return next;
  }

  function createHistory(initial) {
    let stack = [clone(initial)];
    let index = 0;
    return {
      current: () => clone(stack[index]),
      push(state) {
        const next = clone(state);
        if (JSON.stringify(next) === JSON.stringify(stack[index])) return false;
        stack = stack.slice(0, index + 1);
        stack.push(next);
        if (stack.length > 50) stack.shift();
        else index += 1;
        return true;
      },
      canUndo: () => index > 0,
      canRedo: () => index < stack.length - 1,
      undo() {
        if (index <= 0) return null;
        index -= 1;
        return clone(stack[index]);
      },
      redo() {
        if (index >= stack.length - 1) return null;
        index += 1;
        return clone(stack[index]);
      },
      reset(state) {
        stack = [clone(state)];
        index = 0;
      },
    };
  }

  function indexIssues(issues) {
    const byNode = new Map();
    const global = [];
    for (const issue of issues || []) {
      if (issue && issue.node) {
        if (!byNode.has(issue.node)) byNode.set(issue.node, []);
        byNode.get(issue.node).push(issue);
      } else if (issue) {
        global.push(issue);
      }
    }
    return { byNode, global };
  }

  const api = {
    NODE_W,
    NODE_H,
    GRID,
    clone,
    snap,
    slugId,
    nextId,
    defaultConfig,
    blankFactory,
    addNode,
    removeNode,
    addEdge,
    removeEdge,
    portPositions,
    autoLayout,
    createHistory,
    indexIssues,
  };
  AW.factoryModel = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);
