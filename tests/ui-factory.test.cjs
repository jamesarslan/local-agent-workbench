// Unit tests for desktop/ui/factory-model.js: graph edits, topological auto-layout, undo/redo and port geometry.
const assert = require("node:assert/strict");
const test = require("node:test");
const fm = require("../desktop/ui/factory-model.js");

test("blankFactory creates a valid trigger-to-agent starter graph", () => {
  const f = fm.blankFactory("My Test Factory!", "My Test Factory");
  assert.equal(f.schema, "factory@1");
  assert.equal(f.id, "my-test-factory");
  assert.equal(f.nodes.length, 2);
  assert.equal(f.edges.length, 1);
  assert.equal(f.nodes[0].type, "trigger.manual");
  assert.equal(f.nodes[1].type, "agent");
});

test("addNode, addEdge, removeNode and removeEdge keep graph consistent", () => {
  let defn = fm.blankFactory("demo", "Demo");
  const spec = {
    type: "gate.security",
    label: "Security gate",
    config: { reviewer: { default: "none" }, max_diff_kb: { default: 512 } },
  };
  const added = fm.addNode(defn, spec, { x: 700, y: 160 });
  defn = added.defn;
  assert.equal(defn.nodes.length, 3);
  assert.equal(added.node.config.reviewer, "none");

  const wired = fm.addEdge(defn, "n2", "out", added.node.id, "in", false);
  assert.ok(wired);
  defn = wired.defn;
  assert.equal(defn.edges.length, 2);
  // Duplicate edge and self-loop are refused
  assert.equal(fm.addEdge(defn, "n2", "out", added.node.id, "in", false), null);
  assert.equal(fm.addEdge(defn, "n2", "out", "n2", "in", false), null);

  // Removing a node removes its incident edges
  const pruned = fm.removeNode(defn, added.node.id);
  assert.equal(pruned.nodes.length, 2);
  assert.equal(pruned.edges.length, 1);
});

test("autoLayout places nodes left-to-right by topological rank ignoring loop edges", () => {
  const defn = {
    schema: "factory@1",
    id: "loop-test",
    name: "Loop test",
    nodes: [
      { id: "n3", type: "command", name: "Test", x: 0, y: 0, config: {} },
      { id: "n1", type: "trigger.manual", name: "Start", x: 0, y: 0, config: {} },
      { id: "n2", type: "agent", name: "Fix", x: 0, y: 0, config: {} },
    ],
    edges: [
      { id: "e1", from: "n1", from_port: "out", to: "n2", to_port: "in", loop: false },
      { id: "e2", from: "n2", from_port: "out", to: "n3", to_port: "in", loop: false },
      { id: "e3", from: "n3", from_port: "fail", to: "n2", to_port: "in", loop: true },
    ],
  };
  const laid = fm.autoLayout(defn);
  const byId = new Map(laid.nodes.map((n) => [n.id, n]));
  assert.ok(byId.get("n1").x < byId.get("n2").x);
  assert.ok(byId.get("n2").x < byId.get("n3").x);
});

test("createHistory supports undo and redo and ignores no-op pushes", () => {
  const base = fm.blankFactory("h", "H");
  const hist = fm.createHistory(base);
  assert.equal(hist.canUndo(), false);
  assert.equal(hist.push(base), false);

  const modified = fm.clone(base);
  modified.name = "Updated";
  assert.equal(hist.push(modified), true);
  assert.equal(hist.canUndo(), true);
  assert.equal(hist.undo().name, "H");
  assert.equal(hist.canRedo(), true);
  assert.equal(hist.redo().name, "Updated");
});

test("portPositions and indexIssues work for multi-port nodes", () => {
  const pos = fm.portPositions(
    { id: "g1", type: "gate.security", x: 100, y: 200 },
    { ports: { in: ["in"], out: ["pass", "fail"] } },
  );
  assert.equal(pos.in.in.x, 100);
  assert.equal(pos.out.pass.x, 100 + fm.NODE_W);
  assert.ok(pos.out.pass.y < pos.out.fail.y);

  const idx = fm.indexIssues([
    { level: "error", node: "g1", message: "Bad rule" },
    { level: "warning", message: "Global note" },
  ]);
  assert.equal(idx.byNode.get("g1").length, 1);
  assert.equal(idx.global.length, 1);
});
