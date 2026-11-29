// Animated 2.5D isometric game-like Factory Floor watcher: custom workstations, animated conveyor belts,
// expressive worker bots with funny speech bubbles, celebration sparks, and live / replay / demo modes.
(function () {
  "use strict";
  const AW = (window.AW = window.AW || {});
  const el = AW.el;
  const ui = AW.ui;

  const AGENT_TOKENS = ["--fx-agent-1", "--fx-agent-2", "--fx-agent-3", "--fx-agent-4", "--fx-agent-5", "--fx-agent-6"];
  const SKIN_TOKENS = ["--fx-skin-1", "--fx-skin-2", "--fx-skin-3", "--fx-skin-4"];

  const QUIPS = {
    trigger: ["New mail arrived!", "Incoming task!", "Wake up crew!", "Fresh payload!"],
    quarantine: ["Sanitizing text...", "Prompt-inject check", "JSON looks clean", "Airlock sealed"],
    agent: ["Cooking patch...", "128K ctx engaged", "Zero cloud calls", "Reading repo..."],
    council: ["Debating diff...", "Checking edge cases", "Casting votes...", "Consensus time"],
    command: ["Running checks...", "Syntax looks sharp", "Tests spinning...", "Exit code 0!"],
    security: ["Scanning secrets...", "No keys leaked!", "Laser scan clear", "Policy happy"],
    approval: ["Boss! Sign SHA?", "Human eyes needed", "Diff SHA locked!", "Ready to stamp"],
    apply: ["Stamping patch...", "Git tree tidy", "Applying diff...", "Shipped clean!"],
    output: ["Report filed!", "Dispatching note", "Mission complete!", "All wrapped up"],
    idle: ["Coffee break", "Watching inbox", "Ready to roll", "Polishing gears"],
  };

  function roleBucket(type) {
    const t = String(type || "");
    if (t.startsWith("trigger.")) return "trigger";
    if (t === "quarantine") return "quarantine";
    if (t === "council") return "council";
    if (t === "command") return "command";
    if (t === "gate.security") return "security";
    if (t === "gate.approval") return "approval";
    if (t === "apply") return "apply";
    if (t.startsWith("output.")) return "output";
    return "agent";
  }

  function readPalette() {
    const cs = getComputedStyle(document.documentElement);
    const get = (name, fallback) => cs.getPropertyValue(name).trim() || fallback || "currentColor";
    return {
      floorA: get("--fx-floor-a"),
      floorB: get("--fx-floor-b"),
      floorLine: get("--fx-floor-line"),
      wallTop: get("--fx-wall-top"),
      wallLeft: get("--fx-wall-left"),
      wallRight: get("--fx-wall-right"),
      outline: get("--fx-outline"),
      item: get("--fx-item"),
      bubble: get("--fx-bubble"),
      belt: get("--fx-belt"),
      beltStripe: get("--fx-belt-stripe"),
      screen: get("--fx-screen"),
      screenGlow: get("--fx-screen-glow"),
      glass: get("--fx-glass"),
      accent: get("--accent"),
      ok: get("--ok"),
      warn: get("--warn"),
      danger: get("--danger"),
      text: get("--text"),
      muted: get("--text-muted"),
      surface: get("--surface"),
      edge: get("--fx-edge"),
      agents: AGENT_TOKENS.map((t) => get(t)),
      skins: SKIN_TOKENS.map((t) => get(t)),
    };
  }

  function pickQuip(node, state, runStatus, tick, idx) {
    const bucket = roleBucket(node.type);
    const list = QUIPS[bucket] || QUIPS.agent;
    const step = Math.floor((tick + idx * 53) / 140) % list.length;
    if (runStatus === "waiting-approval" && node.type === "gate.approval") return "Boss! Sign SHA?";
    if (state && (state.status === "failed" || state.port === "fail" || state.port === "rejected")) return "Hold up! Blocked";
    if (state && state.status === "running") return list[step];
    if (state && (state.status === "ok" || state.port === "pass" || state.port === "approved")) {
      return bucket === "output" ? "Mission done!" : "Done ✓";
    }
    return QUIPS.idle[Math.floor((tick + idx * 71) / 190) % QUIPS.idle.length];
  }

  AW.factoryFloor = function ({ onSelectNode, fullStage = false, extraControls = [] } = {}) {
    const canvas = el("canvas", {
      class: "fxr-floor-canvas",
      attrs: { role: "img", "aria-label": "Animated 2.5D game-like factory floor" },
    });
    const stage = el("div", { class: "fxr-floor-stage" }, canvas);
    const ctx = canvas.getContext("2d");
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

    let defn = null;
    let realRun = null;
    let stations = [];
    let selectedId = null;
    let palette = readPalette();
    let rafId = null;
    let tick = 0;
    let speed = 1;
    let paused = false;
    let simMode = false; // demo / replay step-by-step animation
    let simProgress = 0; // continuous progress across ordered stations
    let destroyed = false;
    let sparks = [];

    const offTheme = AW.theme ? AW.theme.on(() => (palette = readPalette())) : () => {};

    const tickerMsg = el("span", { class: "fxr-floor-ticker-msg", text: "Crew standing by — click Demo patrol or Start run." });
    const tickerStat = el("span", { class: "hint", text: "0 stations" });

    const simBtn = ui.button("Demo patrol", {
      small: true,
      kind: "primary",
      onClick() {
        simMode = !simMode;
        simProgress = 0;
        paused = false;
        syncButtons();
      },
    });
    const pauseBtn = ui.button("Pause", {
      small: true,
      onClick() {
        paused = !paused;
        syncButtons();
      },
    });
    const speedBtn = ui.button("1x", {
      small: true,
      title: "Toggle animation speed",
      onClick() {
        speed = speed === 1 ? 2 : 1;
        syncButtons();
      },
    });

    function syncButtons() {
      const hasRun = Boolean(realRun && realRun.status && realRun.status !== "running" && realRun.status !== "queued");
      simBtn.textContent = simMode ? "Stop playback" : hasRun ? "Replay run" : "Demo patrol";
      pauseBtn.textContent = paused ? "Resume" : "Pause";
      speedBtn.textContent = speed + "x";
    }

    function effectiveRun(ordered) {
      if (!simMode || !ordered.length) return realRun;
      const nodes = {};
      const activeIdx = Math.min(ordered.length - 1, Math.floor(simProgress));
      for (let i = 0; i < ordered.length; i++) {
        const n = ordered[i];
        if (i < activeIdx) nodes[n.id] = { status: "ok", port: "pass" };
        else if (i === activeIdx) nodes[n.id] = { status: "running" };
      }
      const cur = ordered[activeIdx];
      return {
        status: cur && cur.type === "gate.approval" && simProgress - activeIdx > 0.45 && simProgress - activeIdx < 0.85 ? "waiting-approval" : "running",
        current: cur ? cur.id : null,
        nodes,
        approval: cur && cur.type === "gate.approval" ? { node: cur.id } : null,
        simulated: true,
      };
    }

    function orderNodesTopologically(nodes, edges) {
      if (!nodes.length) return [];
      const byId = new Map(nodes.map((n) => [n.id, n]));
      const indeg = new Map(nodes.map((n) => [n.id, 0]));
      const adj = new Map(nodes.map((n) => [n.id, []]));
      for (const e of edges || []) {
        if (e.loop) continue;
        if (adj.has(e.from) && indeg.has(e.to)) {
          adj.get(e.from).push(e.to);
          indeg.set(e.to, indeg.get(e.to) + 1);
        }
      }
      const q = nodes
        .filter((n) => indeg.get(n.id) === 0 || String(n.type || "").startsWith("trigger."))
        .sort((a, b) => (a.y || 0) - (b.y || 0) || (a.x || 0) - (b.x || 0));
      const seen = new Set(q.map((n) => n.id));
      const ordered = [];
      while (q.length) {
        const cur = q.shift();
        ordered.push(cur);
        for (const dstId of adj.get(cur.id) || []) {
          indeg.set(dstId, indeg.get(dstId) - 1);
          if (indeg.get(dstId) <= 0 && !seen.has(dstId)) {
            seen.add(dstId);
            q.push(byId.get(dstId));
          }
        }
      }
      for (const n of nodes) {
        if (!seen.has(n.id)) ordered.push(n);
      }
      return ordered;
    }

    function computeStations(w, h) {
      const nodes = (defn && defn.nodes) || [];
      if (!nodes.length) return [];
      const ordered = orderNodesTopologically(nodes, (defn && defn.edges) || []);
      const count = ordered.length;
      // Arrange in a clean snake / 2-row isometric assembly line when > 5 stations so stations never crowd
      if (count > 5) {
        const topCount = Math.ceil(count / 2);
        const botCount = count - topCount;
        const padX = Math.max(76, Math.min(120, w * 0.1));
        const spanX = Math.max(200, w - padX * 2);
        const topY = h * 0.34;
        const botY = h * 0.72;
        return ordered.map((node, i) => {
          if (i < topCount) {
            const frac = topCount === 1 ? 0.5 : i / (topCount - 1);
            return { node, sx: padX + frac * spanX, sy: topY + (i % 2 === 0 ? -12 : 12), idx: i };
          }
          const bi = i - topCount;
          // Right-to-left serpentine return for authentic factory floor flow
          const frac = botCount === 1 ? 0.5 : 1 - bi / Math.max(1, botCount - 1);
          return { node, sx: padX + frac * spanX, sy: botY + (bi % 2 === 0 ? -10 : 10), idx: i };
        });
      }
      const padX = Math.max(82, Math.min(130, w * 0.12));
      const spanX = Math.max(160, w - padX * 2);
      const midY = h * 0.54;
      const waveY = Math.min(44, h * 0.13);
      return ordered.map((node, i) => {
        const frac = count === 1 ? 0.5 : i / (count - 1);
        const sx = padX + frac * spanX;
        const sy = midY + (i % 2 === 0 ? -waveY * 0.42 : waveY * 0.48);
        return { node, sx, sy, idx: i };
      });
    }

    function spawnSparks(x, y, col) {
      if (reducedMotion.matches) return;
      for (let i = 0; i < 6; i++) {
        const ang = (Math.PI * 2 * i) / 6 + Math.random() * 0.5;
        sparks.push({
          x,
          y,
          vx: Math.cos(ang) * (0.9 + Math.random() * 1.4),
          vy: -1.4 - Math.random() * 1.6,
          life: 28 + Math.random() * 16,
          col,
        });
      }
    }

    function drawDiamond(cx, cy, rx, ry, fill, stroke) {
      ctx.beginPath();
      ctx.moveTo(cx, cy - ry);
      ctx.lineTo(cx + rx, cy);
      ctx.lineTo(cx, cy + ry);
      ctx.lineTo(cx - rx, cy);
      ctx.closePath();
      if (fill) {
        ctx.fillStyle = fill;
        ctx.fill();
      }
      if (stroke) {
        ctx.strokeStyle = stroke;
        ctx.lineWidth = 1;
        ctx.stroke();
      }
    }

    function drawIsoBox(cx, cy, rx, ry, height, topCol, leftCol, rightCol, outlineCol) {
      ctx.beginPath();
      ctx.moveTo(cx - rx, cy);
      ctx.lineTo(cx, cy + ry);
      ctx.lineTo(cx, cy + ry - height);
      ctx.lineTo(cx - rx, cy - height);
      ctx.closePath();
      ctx.fillStyle = leftCol;
      ctx.fill();
      ctx.strokeStyle = outlineCol;
      ctx.lineWidth = 1.25;
      ctx.stroke();

      ctx.beginPath();
      ctx.moveTo(cx + rx, cy);
      ctx.lineTo(cx, cy + ry);
      ctx.lineTo(cx, cy + ry - height);
      ctx.lineTo(cx + rx, cy - height);
      ctx.closePath();
      ctx.fillStyle = rightCol;
      ctx.fill();
      ctx.stroke();

      drawDiamond(cx, cy - height, rx, ry, topCol, outlineCol);
    }

    function drawConveyor(a, b, active, loop, phase) {
      ctx.save();
      // Conveyor bed
      ctx.beginPath();
      if (loop) {
        ctx.moveTo(a.sx, a.sy + 14);
        ctx.quadraticCurveTo((a.sx + b.sx) / 2, Math.max(a.sy, b.sy) + 76, b.sx, b.sy + 14);
      } else {
        ctx.moveTo(a.sx, a.sy + 8);
        ctx.lineTo(b.sx, b.sy + 8);
      }
      ctx.strokeStyle = palette.outline;
      ctx.lineWidth = loop ? 5 : 11;
      ctx.lineCap = "round";
      ctx.stroke();

      ctx.strokeStyle = loop ? palette.warn : palette.belt;
      ctx.lineWidth = loop ? 2.5 : 8;
      if (loop) ctx.setLineDash([6, 5]);
      ctx.stroke();

      // Animated belt rollers / stripes
      if (!loop) {
        ctx.strokeStyle = active ? palette.accent : palette.beltStripe;
        ctx.lineWidth = 3;
        ctx.setLineDash([5, 9]);
        ctx.lineDashOffset = reducedMotion.matches ? 0 : -(phase * (active ? 0.9 : 0.25));
        ctx.stroke();
      }
      ctx.restore();

      // Moving golden task crate riding along active belt
      if (active && !reducedMotion.matches) {
        const t = ((phase * 0.012) % 1);
        const px = a.sx + (b.sx - a.sx) * t;
        const py = a.sy + 6 + (b.sy - a.sy) * t;
        drawIsoBox(px, py, 7, 3.8, 6, palette.item, palette.warn, palette.wallRight, palette.outline);
      }
    }

    function drawStationMachine(st, topCol, isCurrent, isWaiting, passed, failed, phase) {
      const { node, sx, sy } = st;
      const bucket = roleBucket(node.type);
      const isSelected = selectedId === node.id;

      // Selection halo ring
      if (isSelected || isCurrent || isWaiting) {
        const pulse = reducedMotion.matches ? 0.85 : 0.55 + 0.35 * Math.sin(phase * 0.1);
        ctx.save();
        ctx.globalAlpha = pulse;
        drawDiamond(sx, sy + 10, 42, 22, null, isWaiting ? palette.warn : isSelected ? palette.accent : topCol);
        ctx.lineWidth = 2.4;
        ctx.stroke();
        ctx.restore();
      }

      // Base platform
      const deskH = bucket === "security" ? 12 : bucket === "council" ? 14 : 18;
      const deskRx = bucket === "council" ? 36 : 30;
      const deskRy = bucket === "council" ? 18 : 15;
      drawIsoBox(sx, sy + 10, deskRx, deskRy, deskH, topCol, palette.wallLeft, palette.wallRight, palette.outline);

      // Unique machine details per station type
      if (bucket === "trigger") {
        // Inbox chute & radar antenna
        drawIsoBox(sx - 6, sy - 6, 12, 6, 16, palette.surface, palette.wallLeft, palette.wallRight, palette.outline);
        ctx.strokeStyle = palette.outline;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(sx + 10, sy - 10);
        ctx.lineTo(sx + 14, sy - 30);
        ctx.stroke();
        ctx.beginPath();
        ctx.arc(sx + 14, sy - 32, 4.5, 0, Math.PI * 2);
        ctx.fillStyle = isCurrent || Math.floor(phase / 25) % 2 === 0 ? palette.accent : palette.warn;
        ctx.fill();
        ctx.stroke();
      } else if (bucket === "quarantine") {
        // Glass hazmat dome + sweeping scan line
        ctx.save();
        ctx.fillStyle = palette.glass;
        ctx.strokeStyle = palette.accent;
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.roundRect(sx - 15, sy - 32, 30, 22, 8);
        ctx.fill();
        ctx.stroke();
        const scanY = sy - 30 + ((Math.sin(phase * 0.12) + 1) / 2) * 18;
        ctx.strokeStyle = isCurrent ? palette.warn : palette.screenGlow;
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(sx - 13, scanY);
        ctx.lineTo(sx + 13, scanY);
        ctx.stroke();
        ctx.restore();
      } else if (bucket === "agent") {
        // Dual CRT coding monitor + glowing code bars + mug
        ctx.fillStyle = palette.outline;
        ctx.fillRect(sx - 14, sy - 29, 26, 17);
        ctx.fillStyle = palette.screen;
        ctx.fillRect(sx - 12, sy - 27, 22, 13);
        ctx.fillStyle = isCurrent ? palette.screenGlow : palette.accent;
        const barShift = isCurrent && !reducedMotion.matches ? Math.floor(phase / 8) % 3 : 0;
        for (let line = 0; line < 3; line++) {
          const lw = 7 + ((line + barShift) * 5) % 12;
          ctx.fillRect(sx - 10, sy - 25 + line * 4, lw, 2);
        }
        // Coffee mug on desk
        ctx.fillStyle = palette.surface;
        ctx.strokeStyle = palette.outline;
        ctx.lineWidth = 1;
        ctx.fillRect(sx + 14, sy - 16, 5, 6);
        ctx.strokeRect(sx + 14, sy - 16, 5, 6);
      } else if (bucket === "command") {
        // Server / test runner rack with blinking LEDs
        drawIsoBox(sx, sy - 8, 14, 7, 22, palette.wallTop, palette.screen, palette.wallRight, palette.outline);
        for (let led = 0; led < 3; led++) {
          const on = (Math.floor(phase / 10) + led) % 3 === 0 || passed;
          ctx.fillStyle = failed ? palette.danger : on ? palette.screenGlow : palette.muted;
          ctx.fillRect(sx - 9, sy - 24 + led * 6, 4, 3);
        }
      } else if (bucket === "security") {
        // Tall security laser arch
        ctx.strokeStyle = palette.outline;
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.moveTo(sx - 16, sy - 4);
        ctx.lineTo(sx - 16, sy - 34);
        ctx.lineTo(sx + 16, sy - 34);
        ctx.lineTo(sx + 16, sy - 4);
        ctx.stroke();
        ctx.strokeStyle = failed ? palette.danger : isCurrent ? palette.warn : palette.ok;
        ctx.lineWidth = 2;
        const beamY = sy - 30 + ((Math.sin(phase * 0.16) + 1) / 2) * 22;
        ctx.beginPath();
        ctx.moveTo(sx - 14, beamY);
        ctx.lineTo(sx + 14, beamY);
        ctx.stroke();
      } else if (bucket === "approval") {
        // Supervisor podium with glowing SHA stamp button
        drawIsoBox(sx + 8, sy - 6, 11, 6, 16, palette.wallTop, palette.wallLeft, palette.wallRight, palette.outline);
        ctx.beginPath();
        ctx.arc(sx + 8, sy - 24, 5, 0, Math.PI * 2);
        ctx.fillStyle = isWaiting ? palette.warn : passed ? palette.ok : palette.accent;
        ctx.fill();
        ctx.strokeStyle = palette.outline;
        ctx.lineWidth = 1.2;
        ctx.stroke();
      } else if (bucket === "apply") {
        // Hydraulic press / robotic stamp arm
        const pressDrop = isCurrent && !reducedMotion.matches ? Math.abs(Math.sin(phase * 0.18)) * 8 : 0;
        ctx.strokeStyle = palette.outline;
        ctx.lineWidth = 3;
        ctx.beginPath();
        ctx.moveTo(sx - 14, sy - 8);
        ctx.lineTo(sx - 14, sy - 34);
        ctx.lineTo(sx + 4, sy - 34);
        ctx.lineTo(sx + 4, sy - 24 + pressDrop);
        ctx.stroke();
        drawIsoBox(sx + 4, sy - 16 + pressDrop, 8, 4, 6, palette.item, palette.warn, palette.wallRight, palette.outline);
      } else if (bucket === "output") {
        // Shipping dock parcel stack
        drawIsoBox(sx - 4, sy - 8, 10, 5, 9, palette.item, palette.warn, palette.wallRight, palette.outline);
        drawIsoBox(sx + 8, sy - 6, 8, 4, 7, palette.ok, palette.wallLeft, palette.wallRight, palette.outline);
      }
    }

    function drawAgentSprite(x, y, bodyColor, skinColor, phase, opts = {}) {
      const { carrying = false, active = false, celebrating = false, blocked = false, hat = 0, vote = "" } = opts;
      const bob = (active || celebrating) && !reducedMotion.matches ? Math.abs(Math.sin(phase * (celebrating ? 0.24 : 0.16))) * (celebrating ? 7 : 4.5) : Math.sin(phase * 0.05) * 1.1;
      const py = y - bob;

      // Ground shadow
      ctx.beginPath();
      ctx.ellipse(x, y + 3, 10, 4.5, 0, 0, Math.PI * 2);
      ctx.fillStyle = palette.floorLine;
      ctx.fill();

      // Legs
      const stride = active && !reducedMotion.matches ? Math.sin(phase * 0.18) * 3.8 : 0;
      ctx.strokeStyle = palette.outline;
      ctx.lineWidth = 2.6;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(x - 3.5, py - 6);
      ctx.lineTo(x - 3.5 - stride, py + 1.5);
      ctx.moveTo(x + 3.5, py - 6);
      ctx.lineTo(x + 3.5 + stride, py + 1.5);
      ctx.stroke();

      // Arms (waving when celebrating/blocked, typing when active)
      const armWave = celebrating || blocked ? Math.sin(phase * 0.28) * 6 : active ? Math.sin(phase * 0.25) * 2.5 : 0;
      ctx.strokeStyle = palette.outline;
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      ctx.moveTo(x - 7, py - 16);
      ctx.lineTo(x - 12, py - (celebrating || blocked ? 23 + armWave : 11 + armWave));
      ctx.moveTo(x + 7, py - 16);
      ctx.lineTo(x + 12, py - (celebrating || blocked ? 23 - armWave : 11 - armWave));
      ctx.stroke();

      // Torso
      ctx.fillStyle = bodyColor;
      ctx.strokeStyle = palette.outline;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.roundRect(x - 7.5, py - 21, 15, 15, 4);
      ctx.fill();
      ctx.stroke();

      // Head
      ctx.fillStyle = skinColor;
      ctx.beginPath();
      ctx.arc(x, py - 27.5, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      // Fun hat / headset variant
      if (hat === 0) {
        // Hard hat
        ctx.fillStyle = palette.item;
        ctx.beginPath();
        ctx.arc(x, py - 30, 7.2, Math.PI, 0);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();
      } else if (hat === 1) {
        // Headphones
        ctx.strokeStyle = palette.accent;
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.arc(x, py - 28, 8.2, Math.PI * 1.05, -0.05);
        ctx.stroke();
      }

      // Blinking eyes
      const blinking = Math.floor(phase) % 150 < 5;
      ctx.fillStyle = palette.outline;
      if (blinking) {
        ctx.fillRect(x - 3.5, py - 27.5, 2.5, 1);
        ctx.fillRect(x + 1.2, py - 27.5, 2.5, 1);
      } else {
        ctx.fillRect(x - 3.2, py - 28.5, 2, 2.2);
        ctx.fillRect(x + 1.4, py - 28.5, 2, 2.2);
      }

      // Carried gold task crate
      if (carrying) {
        drawIsoBox(x + 11, py - 12, 6.5, 3.4, 6, palette.item, palette.warn, palette.wallRight, palette.outline);
      }
      // Voting paddle for council members
      if (vote) {
        ctx.fillStyle = vote === "pass" ? palette.ok : palette.danger;
        ctx.strokeStyle = palette.outline;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(x + 13, py - 26, 5, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
      }
    }

    function drawBubble(x, y, text, tone) {
      if (!text) return;
      ctx.font = "600 11px system-ui, sans-serif";
      const tw = ctx.measureText(text).width;
      const bw = Math.max(54, tw + 16);
      const bh = 22;
      const bx = x - bw / 2;
      const by = y - bh;
      ctx.fillStyle = palette.bubble;
      ctx.strokeStyle = tone === "danger" ? palette.danger : tone === "warn" ? palette.warn : tone === "ok" ? palette.ok : palette.accent;
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.roundRect(bx, by, bw, bh, 8);
      ctx.fill();
      ctx.stroke();
      // Speech tail triangle
      ctx.beginPath();
      ctx.moveTo(x - 4, by + bh);
      ctx.lineTo(x + 4, by + bh);
      ctx.lineTo(x, by + bh + 5);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = palette.text;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(text, x, by + bh / 2);
    }

    function drawHud(w, ordered, activeRun) {
      const states = (activeRun && activeRun.nodes) || {};
      const doneCount = ordered.filter((n) => states[n.id] && states[n.id].status === "ok").length;
      const label = (defn && (defn.name || defn.id)) || "Factory floor";
      const modeText = simMode ? "DEMO / REPLAY" : activeRun ? String(activeRun.status || "live").toUpperCase() : "STANDBY";
      const hudText = `${label}  ·  ${doneCount}/${ordered.length} stations  ·  ${modeText}`;
      ctx.font = "600 12px system-ui, sans-serif";
      const tw = ctx.measureText(hudText).width;
      ctx.fillStyle = palette.bubble;
      ctx.strokeStyle = palette.edge;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.roundRect(14, 12, tw + 24, 28, 8);
      ctx.fill();
      ctx.stroke();
      ctx.fillStyle = palette.text;
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(hudText, 26, 26);
    }

    function drawFrame() {
      if (destroyed) return;
      const rect = stage.getBoundingClientRect();
      const w = Math.max(420, Math.round(rect.width || 900));
      const h = Math.max(320, Math.round(rect.height || 440));
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      if (canvas.width !== w * dpr || canvas.height !== h * dpr) {
        canvas.width = w * dpr;
        canvas.height = h * dpr;
      }

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);

      // Isometric checkered factory floor
      const tileW = 54;
      const tileH = 27;
      for (let row = -2; row < Math.ceil(h / (tileH / 2)) + 4; row++) {
        for (let col = -2; col < Math.ceil(w / tileW) + 4; col++) {
          const cx = col * tileW + (row % 2 === 0 ? 0 : tileW / 2);
          const cy = row * (tileH / 2);
          drawDiamond(cx, cy, tileW / 2, tileH / 2, (row + col) % 2 === 0 ? palette.floorA : palette.floorB, palette.floorLine);
        }
      }

      stations = computeStations(w, h);
      const ordered = stations.map((s) => s.node);
      const run = effectiveRun(ordered);
      const byId = new Map(stations.map((s) => [s.node.id, s]));
      const nodeStates = (run && run.nodes) || {};
      const runStatus = (run && run.status) || "";
      const currentId = (run && run.current) || (run && run.approval && run.approval.node) || null;

      // Advance simulation progress smoothly
      if (simMode && !paused && ordered.length && !reducedMotion.matches) {
        const prevFloor = Math.floor(simProgress);
        simProgress += 0.0085 * speed;
        const nextFloor = Math.floor(simProgress);
        if (nextFloor > prevFloor && prevFloor < stations.length) {
          const finishedSt = stations[prevFloor];
          if (finishedSt) spawnSparks(finishedSt.sx, finishedSt.sy - 24, palette.ok);
        }
        if (simProgress >= ordered.length + 0.6) {
          simProgress = 0;
        }
      }

      // Draw conveyor belts
      for (const edge of (defn && defn.edges) || []) {
        const a = byId.get(edge.from);
        const b = byId.get(edge.to);
        if (!a || !b) continue;
        const activeEdge = Boolean(nodeStates[edge.from] && (b.node.id === currentId || nodeStates[edge.to])) || runStatus === "running";
        drawConveyor(a, b, activeEdge, edge.loop, tick);
      }

      // Draw stations & crew sprites (collect bubbles for top-most pass so couriers never overlap text)
      let activeTicker = "";
      const bubbles = [];
      for (const st of stations) {
        const { node, sx, sy, idx } = st;
        const nState = nodeStates[node.id];
        const isCurrent = node.id === currentId;
        const isWaiting = runStatus === "waiting-approval" && node.type === "gate.approval";
        const passed = Boolean(nState && nState.status === "ok" && nState.port !== "fail" && nState.port !== "rejected");
        const failed = Boolean(nState && (nState.status === "failed" || nState.port === "fail" || nState.port === "rejected"));

        const topCol = isWaiting ? palette.warn : isCurrent ? palette.accent : failed ? palette.danger : passed ? palette.ok : palette.wallTop;

        drawStationMachine(st, topCol, isCurrent, isWaiting, passed, failed, tick);

        // Crew sprites stationed at each workstation
        if (node.type === "council") {
          const votes = (nState && Array.isArray(nState.votes) && nState.votes) || [];
          const count = Math.min(4, Math.max(2, ((node.config && node.config.members) || []).length));
          for (let m = 0; m < count; m++) {
            const angle = (m / count) * Math.PI * 2 + 0.45;
            const ax = sx + Math.cos(angle) * 28;
            const ay = sy + Math.sin(angle) * 13 + 6;
            drawAgentSprite(ax, ay, palette.agents[(idx + m) % palette.agents.length], palette.skins[(idx + m) % palette.skins.length], tick + m * 17, {
              active: isCurrent,
              celebrating: passed,
              hat: m % 2,
              vote: votes[m] ? votes[m].vote : "",
            });
          }
        } else {
          drawAgentSprite(sx - 24, sy + 18, palette.agents[idx % palette.agents.length], palette.skins[idx % palette.skins.length], tick + idx * 19, {
            carrying: passed || isCurrent,
            active: isCurrent || isWaiting || (!runStatus && idx % 2 === 0),
            celebrating: passed && (runStatus === "succeeded" || simMode),
            blocked: failed,
            hat: idx % 3,
          });
        }

        // Station plate & label
        const shortName = String(node.name || node.type).slice(0, 22);
        ctx.font = "600 11px system-ui, sans-serif";
        const lw = ctx.measureText(shortName).width + 12;
        ctx.fillStyle = palette.surface;
        ctx.strokeStyle = selectedId === node.id ? palette.accent : palette.edge;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.roundRect(sx - lw / 2, sy + 26, lw, 19, 5);
        ctx.fill();
        ctx.stroke();
        ctx.fillStyle = palette.text;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(shortName, sx, sy + 35.5);

        // Funny rotating speech bubbles on active, waiting, failed, or featured idle station
        const showIdleChatter = !currentId && Math.floor(tick / 150) % Math.max(1, stations.length) === idx;
        if (isCurrent || isWaiting || failed || showIdleChatter) {
          const text = pickQuip(node, nState, runStatus, tick, idx);
          bubbles.push({ x: sx, y: sy - 46, text, tone: failed ? "danger" : isWaiting ? "warn" : passed ? "ok" : "info" });
          activeTicker = `[${shortName}] ${text}`;
        }
      }

      // Roaming courier bot sprinting along the conveyor toward the active station (or patrolling in standby)
      if (stations.length >= 2) {
        const edges = (defn && defn.edges) || [];
        let fromSt = stations[0];
        let toSt = stations[1];
        if (currentId && byId.has(currentId)) {
          toSt = byId.get(currentId);
          const prevEdge = edges.find((e) => e.to === currentId && byId.has(e.from));
          if (prevEdge) fromSt = byId.get(prevEdge.from);
        } else {
          const hop = Math.floor(tick / 140) % (stations.length - 1);
          fromSt = stations[hop];
          toSt = stations[hop + 1];
        }
        const prog = reducedMotion.matches ? 0.5 : (tick % 140) / 140;
        const cx = fromSt.sx + (toSt.sx - fromSt.sx) * prog;
        const cy = fromSt.sy + (toSt.sy - fromSt.sy) * prog + 12;
        drawAgentSprite(cx, cy, palette.agents[1], palette.skins[0], tick * 1.4, {
          carrying: true,
          active: !paused,
          hat: 0,
        });
      }

      // Speech bubbles drawn on top of all stations & couriers
      for (const b of bubbles) drawBubble(b.x, b.y, b.text, b.tone);

      // Celebration confetti / spark particles
      for (let i = sparks.length - 1; i >= 0; i--) {
        const p = sparks[i];
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.08;
        p.life -= 1;
        if (p.life <= 0) {
          sparks.splice(i, 1);
          continue;
        }
        ctx.fillStyle = p.col;
        ctx.fillRect(p.x - 2, p.y - 2, 4, 4);
      }

      drawHud(w, ordered, run);
      ctx.restore();

      if (activeTicker && tick % 20 === 0) tickerMsg.textContent = activeTicker;
      tickerStat.textContent = stations.length + " stations · click any workstation to inspect";

      if (!paused) tick += speed;
      if (!reducedMotion.matches) rafId = requestAnimationFrame(drawFrame);
    }

    canvas.addEventListener("click", (ev) => {
      const rect = canvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const y = ev.clientY - rect.top;
      for (const st of stations) {
        if (Math.hypot(x - st.sx, y - st.sy) <= 44) {
          selectedId = st.node.id;
          spawnSparks(st.sx, st.sy - 20, palette.accent);
          onSelectNode && onSelectNode(st.node.id);
          return;
        }
      }
    });

    const ro = typeof ResizeObserver === "function" ? new ResizeObserver(() => !destroyed && drawFrame()) : null;
    if (ro) ro.observe(stage);

    function start() {
      if (rafId) cancelAnimationFrame(rafId);
      syncButtons();
      drawFrame();
    }

    const bar = el(
      "div",
      { class: "fxr-floor-bar" },
      el("div", { class: "fxc-toolbar-group" }, ...extraControls),
      el("div", { class: "fxc-toolbar-group" }, simBtn, pauseBtn, speedBtn),
    );
    const tickerBar = el("div", { class: "fxr-floor-ticker" }, tickerMsg, tickerStat);
    const wrap = el("div", { class: "fxr-floor-wrap" + (fullStage ? " full-stage" : "") }, bar, stage, tickerBar);

    return {
      el: wrap,
      update(nextDefn, nextRun, { autoDemo = false } = {}) {
        defn = nextDefn;
        realRun = nextRun;
        if (autoDemo && !nextRun) simMode = true;
        palette = readPalette();
        start();
      },
      setSelected(nodeId) {
        selectedId = nodeId;
      },
      destroy() {
        destroyed = true;
        if (rafId) cancelAnimationFrame(rafId);
        if (ro) ro.disconnect();
        offTheme();
      },
    };
  };
})();
