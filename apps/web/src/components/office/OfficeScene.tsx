"use client";

import { useEffect, useRef, useState } from "react";
import { AVATAR_MODEL_URL } from "@/components/AssistantAvatar";
import { canLoadBigModels, type OfficeStatus, type Room, type RoomId } from "@/lib/office";

// The Virtual Office floor: an isometric three.js scene built from simple shapes in code (no outside art), so every
// piece is ours to use. Characters are low-poly figures in each agent's colour with a name-and-status bubble; Mira
// uses her own model (/models/nova.glb) on wide screens and a simple figure on phones, where 8 MB is too much.
// three.js loads on demand. Drawing stops while the tab is hidden; the pixel ratio is capped and there are no
// real-time shadows, to stay smooth on phones.

export interface SceneRoom {
  room: Room;
  label: string;
}

export interface SceneAgent {
  id: string;
  name: string;
  statusLabel: string;
  status: OfficeStatus;
  color: string;
  x: number;
  z: number;
  /** Sits at a desk (not at the meeting table or in Mira's corner). */
  desk: boolean;
  /** Speaking in the live meeting. */
  speaking: boolean;
  selected: boolean;
}

export type ScenePick = { agent: string } | { room: RoomId };

type Three = typeof import("three");
type Object3D = import("three").Object3D;

export const STATUS_COLORS: Record<OfficeStatus, string> = {
  working: "#22c55e",
  reviewing: "#f59e0b",
  meeting: "#38bdf8",
  idle: "#94a3b8",
  offline: "#ef4444",
};

const FLOOR = { x0: -16, x1: 16, z0: -9, z1: 9 };

interface CharacterRec {
  group: import("three").Group;
  bubble: import("three").Sprite;
  bubbleTex: import("three").CanvasTexture;
  bubbleKey: string;
  desk: import("three").Group;
  screen: import("three").MeshBasicMaterial;
  ring: import("three").Mesh;
  body: import("three").Group;
  target: import("three").Vector3;
  phase: number;
  data: SceneAgent;
}

export function OfficeScene({
  rooms,
  agents,
  onPick,
  onFailed,
  zoomInLabel,
  zoomOutLabel,
}: {
  rooms: SceneRoom[];
  agents: SceneAgent[];
  onPick: (pick: ScenePick) => void;
  onFailed: () => void;
  zoomInLabel: string;
  zoomOutLabel: string;
}) {
  const host = useRef<HTMLDivElement>(null);
  const latest = useRef({ rooms, agents, onPick, onFailed });
  const api = useRef<{ sync: () => void; zoom: (f: number) => void } | null>(null);
  const [ready, setReady] = useState(false);

  useEffect(() => {
    latest.current = { rooms, agents, onPick, onFailed };
    api.current?.sync();
  }, [rooms, agents, onPick, onFailed]);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let disposed = false;
    let cleanup = () => {};

    void (async () => {
      let THREE: Three;
      try {
        THREE = await import("three");
      } catch {
        if (!disposed) latest.current.onFailed();
        return;
      }
      if (disposed) return;
      let renderer: import("three").WebGLRenderer;
      try {
        renderer = new THREE.WebGLRenderer({ antialias: (window.devicePixelRatio || 1) < 2, alpha: false, powerPreference: "low-power" });
      } catch {
        latest.current.onFailed(); // no WebGL
        return;
      }
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5));
      renderer.outputColorSpace = THREE.SRGBColorSpace;
      renderer.setClearColor(0x0f1626);
      const canvas = renderer.domElement;
      canvas.style.display = "block";
      canvas.style.touchAction = "none";
      canvas.setAttribute("aria-hidden", "true");
      el.appendChild(canvas);

      const scene = new THREE.Scene();
      scene.add(new THREE.HemisphereLight(0xdfe8ff, 0x2a3350, 1.6));
      const sun = new THREE.DirectionalLight(0xffffff, 1.4);
      sun.position.set(8, 14, 6);
      scene.add(sun);

      // ---- shared materials and shapes (disposed at the end) ----
      const owned: { dispose: () => void }[] = [];
      const own = <T extends { dispose: () => void }>(x: T) => (owned.push(x), x);
      const mat = (color: string | number, extra: Partial<import("three").MeshStandardMaterialParameters> = {}) =>
        own(new THREE.MeshStandardMaterial({ color, roughness: 0.85, metalness: 0.05, ...extra }));
      const box = (w: number, h: number, d: number) => own(new THREE.BoxGeometry(w, h, d));
      const mesh = (g: import("three").BufferGeometry, m: import("three").Material, x = 0, y = 0, z = 0) => {
        const o = new THREE.Mesh(g, m);
        o.position.set(x, y, z);
        return o;
      };

      const wood = mat("#8b6a4e");
      const deskTop = mat("#d9d4c7");
      const darkMetal = mat("#39414f", { metalness: 0.4, roughness: 0.5 });
      const glass = mat("#9fd3ff", { transparent: true, opacity: 0.16, roughness: 0.1, metalness: 0.1, depthWrite: false });
      const frameMat = mat("#cbd5e1", { metalness: 0.3, roughness: 0.4 });
      const leaf = mat("#3fa66a");
      const pot = mat("#e5e7eb");
      const skin = mat("#f3d2b3");
      const sofa = mat("#6d5bd0");

      // ---- floor and rooms ----
      const floor = mesh(box(FLOOR.x1 - FLOOR.x0, 0.2, FLOOR.z1 - FLOOR.z0), mat("#1d2638"), 0, -0.1, 0);
      scene.add(floor);
      const roomLayer = new THREE.Group();
      scene.add(roomLayer);

      const plant = (x: number, z: number) => {
        const g = new THREE.Group();
        g.add(mesh(own(new THREE.CylinderGeometry(0.25, 0.2, 0.45, 10)), pot, 0, 0.22, 0));
        g.add(mesh(own(new THREE.IcosahedronGeometry(0.42, 0)), leaf, 0, 0.75, 0));
        g.position.set(x, 0, z);
        return g;
      };

      const label = (text: string, scale = 1) => {
        const c = document.createElement("canvas");
        c.width = 512;
        c.height = 96;
        const ctx = c.getContext("2d");
        if (ctx) {
          ctx.font = "600 44px 'Noto Sans Thai', system-ui, sans-serif";
          ctx.textAlign = "center";
          ctx.textBaseline = "middle";
          ctx.lineWidth = 8;
          ctx.strokeStyle = "rgba(10,14,24,0.85)";
          ctx.strokeText(text, 256, 50);
          ctx.fillStyle = "#f8fafc";
          ctx.fillText(text, 256, 50);
        }
        const tex = own(new THREE.CanvasTexture(c));
        tex.colorSpace = THREE.SRGBColorSpace;
        const s = new THREE.Sprite(own(new THREE.SpriteMaterial({ map: tex, depthTest: false, transparent: true })));
        s.scale.set(5.2 * scale, 0.975 * scale, 1);
        s.renderOrder = 10;
        return s;
      };

      const buildRooms = () => {
        for (const child of [...roomLayer.children]) roomLayer.remove(child);
        for (const { room, label: text } of latest.current.rooms) {
          const w = room.x1 - room.x0;
          const d = room.z1 - room.z0;
          const cx = (room.x0 + room.x1) / 2;
          const cz = (room.z0 + room.z1) / 2;
          const tile = mesh(box(w - 0.3, 0.06, d - 0.3), mat(room.color), cx, 0.03, cz);
          tile.userData.pick = { room: room.id };
          roomLayer.add(tile);
          if (room.walls) {
            // tall glass on the back and left, a low rail on the front and right so the camera sees in
            const walls: [number, number, number, number, number][] = [
              [cx, cz - d / 2 + 0.15, w - 0.3, 0.08, 2.2],
              [room.x0 + 0.15, cz, 0.08, d - 0.3, 2.2],
              [cx, cz + d / 2 - 0.15, w - 0.3, 0.08, 0.55],
              [room.x1 - 0.15, cz, 0.08, d - 0.3, 0.55],
            ];
            for (const [x, z, ww, dd, h] of walls) {
              roomLayer.add(mesh(box(ww, h, dd), glass, x, h / 2, z));
              roomLayer.add(mesh(box(ww + 0.02, 0.06, dd + 0.02), frameMat, x, h, z));
            }
          }
          const tag = label(text, 0.9);
          tag.position.set(cx, room.walls ? 2.9 : 1.6, room.z0 + 0.6);
          tag.userData.pick = { room: room.id };
          roomLayer.add(tag);
          roomLayer.add(plant(room.x0 + 0.7, room.z0 + 0.7));
          if (room.id === "meeting") {
            const table = new THREE.Group();
            table.add(mesh(own(new THREE.CylinderGeometry(1.5, 1.5, 0.1, 32)), wood, 0, 0.78, 0));
            table.add(mesh(own(new THREE.CylinderGeometry(0.15, 0.3, 0.75, 12)), darkMetal, 0, 0.38, 0));
            table.position.set(cx, 0, cz);
            table.userData.pick = { room: room.id };
            roomLayer.add(table);
            roomLayer.add(mesh(box(3.2, 1.8, 0.08), mat("#0b1220", { emissive: "#1e3a8a", emissiveIntensity: 0.6 }), cx, 1.6, room.z0 + 0.35));
          }
          if (room.id === "cafe") {
            roomLayer.add(mesh(box(5, 1.05, 1), wood, cx, 0.53, cz - 1));
            roomLayer.add(mesh(box(5.1, 0.08, 1.1), deskTop, cx, 1.08, cz - 1));
            roomLayer.add(mesh(box(0.6, 0.7, 0.5), darkMetal, cx - 1.6, 1.45, cz - 1.1));
            for (const dx of [-1.5, 0, 1.5]) {
              roomLayer.add(mesh(own(new THREE.CylinderGeometry(0.3, 0.3, 0.08, 16)), sofa, cx + dx, 0.75, cz + 0.4));
              roomLayer.add(mesh(own(new THREE.CylinderGeometry(0.05, 0.05, 0.7, 8)), darkMetal, cx + dx, 0.36, cz + 0.4));
            }
          }
          if (room.id === "mira") {
            roomLayer.add(mesh(box(3.4, 0.5, 1), sofa, cx, 0.3, room.z1 - 1.4));
            roomLayer.add(mesh(box(3.4, 0.8, 0.3), sofa, cx, 0.7, room.z1 - 0.95));
            roomLayer.add(plant(room.x1 - 0.8, room.z1 - 0.8));
          }
        }
      };

      // ---- characters ----
      const characters = new Map<string, CharacterRec>();
      const charLayer = new THREE.Group();
      scene.add(charLayer);
      const bodyGeo = own(new THREE.CapsuleGeometry(0.32, 0.55, 4, 12));
      const headGeo = own(new THREE.SphereGeometry(0.3, 16, 12));
      const ringGeo = own(new THREE.RingGeometry(0.55, 0.7, 32));

      const drawBubble = (ctx: CanvasRenderingContext2D, a: SceneAgent) => {
        const W = 512;
        const H = 168;
        ctx.clearRect(0, 0, W, H);
        ctx.fillStyle = "rgba(15,22,38,0.92)";
        ctx.strokeStyle = a.speaking ? "#38bdf8" : a.color;
        ctx.lineWidth = 6;
        ctx.beginPath();
        ctx.roundRect(8, 8, W - 16, H - 40, 28);
        ctx.fill();
        ctx.stroke();
        ctx.beginPath(); // the tail
        ctx.moveTo(W / 2 - 18, H - 34);
        ctx.lineTo(W / 2, H - 8);
        ctx.lineTo(W / 2 + 18, H - 34);
        ctx.fill();
        ctx.textBaseline = "middle";
        ctx.fillStyle = "#f8fafc";
        ctx.font = "700 40px 'Noto Sans Thai', system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.fillText(fit(ctx, a.name, W - 60), W / 2, 50);
        ctx.font = "500 32px 'Noto Sans Thai', system-ui, sans-serif";
        const status = fit(ctx, a.statusLabel, W - 110);
        const tw = ctx.measureText(status).width;
        const x0 = W / 2 - (tw + 34) / 2;
        ctx.fillStyle = STATUS_COLORS[a.status];
        ctx.beginPath();
        ctx.arc(x0 + 10, 98, 10, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = "#cbd5e1";
        ctx.textAlign = "left";
        ctx.fillText(status, x0 + 34, 99);
      };

      const makeCharacter = (a: SceneAgent): CharacterRec => {
        const group = new THREE.Group();
        group.userData.pick = { agent: a.id };
        const body = new THREE.Group();
        body.add(mesh(bodyGeo, mat(a.color), 0, 0.62, 0));
        body.add(mesh(headGeo, skin, 0, 1.42, 0));
        group.add(body);
        const desk = new THREE.Group();
        desk.add(mesh(box(1.5, 0.08, 0.75), deskTop, 0, 0.78, -0.75));
        for (const dx of [-0.65, 0.65]) desk.add(mesh(box(0.06, 0.76, 0.6), darkMetal, dx, 0.38, -0.75));
        desk.add(mesh(box(0.7, 0.45, 0.05), darkMetal, 0, 1.1, -0.95));
        const screen = own(new THREE.MeshBasicMaterial({ color: "#1e293b" }));
        desk.add(mesh(box(0.62, 0.37, 0.01), screen, 0, 1.1, -0.92));
        group.add(desk);
        const ring = mesh(ringGeo, own(new THREE.MeshBasicMaterial({ color: "#38bdf8", transparent: true, opacity: 0.9, side: THREE.DoubleSide })), 0, 0.08, 0);
        ring.rotation.x = -Math.PI / 2;
        group.add(ring);
        const c = document.createElement("canvas");
        c.width = 512;
        c.height = 168;
        const bubbleTex = own(new THREE.CanvasTexture(c));
        bubbleTex.colorSpace = THREE.SRGBColorSpace;
        const bubble = new THREE.Sprite(own(new THREE.SpriteMaterial({ map: bubbleTex, depthTest: false, transparent: true })));
        bubble.scale.set(3.1, 1.02, 1);
        bubble.position.set(0, 2.6, 0);
        bubble.renderOrder = 20;
        bubble.userData.pick = { agent: a.id };
        group.add(bubble);
        group.position.set(a.x, 0, a.z);
        charLayer.add(group);
        return { group, bubble, bubbleTex, bubbleKey: "", desk, screen, ring, body, target: new THREE.Vector3(a.x, 0, a.z), phase: Math.random() * 6, data: a };
      };

      const updateCharacter = (rec: CharacterRec, a: SceneAgent) => {
        rec.data = a;
        rec.target.set(a.x, 0, a.z);
        rec.desk.visible = a.desk;
        rec.screen.color.set(a.status === "working" || a.status === "reviewing" ? a.color : "#1e293b");
        rec.ring.visible = a.speaking || a.selected;
        (rec.ring.material as import("three").MeshBasicMaterial).color.set(a.speaking ? "#38bdf8" : "#f8fafc");
        const key = [a.name, a.statusLabel, a.status, a.speaking, a.color].join("|");
        if (key !== rec.bubbleKey) {
          const ctx = (rec.bubbleTex.image as HTMLCanvasElement).getContext("2d");
          if (ctx) drawBubble(ctx, a);
          rec.bubbleTex.needsUpdate = true;
          rec.bubbleKey = key;
        }
      };

      const sync = () => {
        buildRoomsIfChanged();
        const wanted = new Set<string>();
        for (const a of latest.current.agents) {
          wanted.add(a.id);
          const rec = characters.get(a.id) ?? makeCharacter(a);
          characters.set(a.id, rec);
          updateCharacter(rec, a);
        }
        for (const [id, rec] of characters) {
          if (!wanted.has(id)) {
            charLayer.remove(rec.group);
            characters.delete(id);
          }
        }
        placeMira();
      };
      let roomsKey = "";
      const buildRoomsIfChanged = () => {
        const key = latest.current.rooms.map((r) => `${r.room.id}:${r.label}`).join("|");
        if (key === roomsKey) return;
        roomsKey = key;
        buildRooms();
      };

      // ---- Mira's own model, on wide screens only ----
      let mira: Object3D | null = null;
      const placeMira = () => {
        const rec = characters.get("mira");
        if (!rec || !mira) return;
        rec.body.visible = false;
        if (mira.parent !== rec.group) rec.group.add(mira);
      };
      if (canLoadBigModels(window)) {
        void import("three/examples/jsm/loaders/GLTFLoader.js")
          .then(({ GLTFLoader }) => new GLTFLoader().loadAsync(AVATAR_MODEL_URL))
          .then((gltf) => {
            if (disposed) return;
            const model = gltf.scene;
            const bounds = new THREE.Box3().setFromObject(model);
            const h = bounds.max.y - bounds.min.y || 1;
            model.scale.setScalar(2.2 / h);
            model.position.y = -bounds.min.y * (2.2 / h);
            mira = model;
            placeMira();
          })
          .catch(() => {}); // the simple figure stays
      }

      // ---- camera: isometric, drag to pan, wheel or buttons to zoom ----
      const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 200);
      camera.zoom = 1.5; // start close enough to read the bubbles; zoom out for the whole floor
      const target = new THREE.Vector3(0, 0, 0.5);
      const iso = new THREE.Vector3(1, 1.05, 1).normalize().multiplyScalar(60);
      const place = () => {
        camera.position.copy(target).add(iso);
        camera.lookAt(target);
      };
      const resize = () => {
        const w = el.clientWidth || 1;
        const h = el.clientHeight || 1;
        renderer.setSize(w, h, false);
        canvas.style.width = "100%";
        canvas.style.height = "100%";
        const aspect = w / h;
        // fit the whole floor: about 36 units wide and 20 tall in this view
        const half = Math.max(18 / aspect, 10);
        camera.left = -half * aspect;
        camera.right = half * aspect;
        camera.top = half;
        camera.bottom = -half;
        camera.updateProjectionMatrix();
        place();
      };
      const ro = new ResizeObserver(resize);
      ro.observe(el);
      resize();

      const zoom = (f: number) => {
        camera.zoom = Math.max(0.8, Math.min(4, camera.zoom * f));
        camera.updateProjectionMatrix();
      };
      const onWheel = (e: WheelEvent) => {
        e.preventDefault();
        zoom(e.deltaY < 0 ? 1.1 : 1 / 1.1);
      };
      canvas.addEventListener("wheel", onWheel, { passive: false });

      const raycaster = new THREE.Raycaster();
      const ndc = new THREE.Vector2();
      const pickAt = (clientX: number, clientY: number): ScenePick | null => {
        const r = canvas.getBoundingClientRect();
        ndc.set(((clientX - r.left) / r.width) * 2 - 1, -((clientY - r.top) / r.height) * 2 + 1);
        raycaster.setFromCamera(ndc, camera);
        const hits = raycaster.intersectObjects([charLayer, roomLayer], true);
        // characters win over the room they stand in
        let roomPick: ScenePick | null = null;
        for (const hit of hits) {
          let o: Object3D | null = hit.object;
          while (o && !o.userData.pick) o = o.parent;
          if (!o || !o.visible) continue;
          const pick = o.userData.pick as ScenePick;
          if ("agent" in pick) return pick;
          roomPick ??= pick;
        }
        return roomPick;
      };

      let drag: { x: number; y: number; moved: boolean; id: number } | null = null;
      const onDown = (e: PointerEvent) => {
        drag = { x: e.clientX, y: e.clientY, moved: false, id: e.pointerId };
        canvas.setPointerCapture?.(e.pointerId);
      };
      const right = new THREE.Vector3();
      const fwd = new THREE.Vector3();
      const onMove = (e: PointerEvent) => {
        if (drag && drag.id === e.pointerId) {
          const dx = e.clientX - drag.x;
          const dy = e.clientY - drag.y;
          if (!drag.moved && Math.hypot(dx, dy) < 6) return;
          drag.moved = true;
          drag.x = e.clientX;
          drag.y = e.clientY;
          const unitsPerPx = (camera.right - camera.left) / camera.zoom / (canvas.clientWidth || 1);
          right.set(1, 0, -1).normalize();
          fwd.set(1, 0, 1).normalize();
          target.addScaledVector(right, -dx * unitsPerPx);
          target.addScaledVector(fwd, -dy * unitsPerPx * 1.4);
          target.x = Math.max(FLOOR.x0, Math.min(FLOOR.x1, target.x));
          target.z = Math.max(FLOOR.z0, Math.min(FLOOR.z1, target.z));
          place();
          return;
        }
        if (e.pointerType === "mouse") canvas.style.cursor = pickAt(e.clientX, e.clientY) ? "pointer" : "grab";
      };
      const onUp = (e: PointerEvent) => {
        const was = drag;
        drag = null;
        if (!was || was.moved) return;
        const pick = pickAt(e.clientX, e.clientY);
        if (pick) latest.current.onPick(pick);
      };
      canvas.addEventListener("pointerdown", onDown);
      canvas.addEventListener("pointermove", onMove);
      canvas.addEventListener("pointerup", onUp);
      canvas.addEventListener("pointercancel", () => (drag = null));

      // ---- animation ----
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const clock = new THREE.Clock();
      let raf = 0;
      const frame = () => {
        raf = requestAnimationFrame(frame);
        const dt = Math.min(clock.getDelta(), 0.1);
        const t = clock.elapsedTime;
        for (const rec of characters.values()) {
          // glide (no walking) to a new spot, e.g. from a desk to the meeting table
          rec.group.position.lerp(rec.target, reduced ? 1 : 1 - Math.exp(-dt * 3));
          const busy = rec.data.status === "working" || rec.data.status === "reviewing" || rec.data.speaking;
          const k = reduced ? 0 : 1;
          rec.bubble.position.y = 2.6 + Math.sin(t * 2 + rec.phase) * 0.06 * k;
          rec.body.position.y = busy ? Math.abs(Math.sin(t * (rec.data.speaking ? 8 : 4) + rec.phase)) * 0.06 * k : 0;
          if (rec.ring.visible) rec.ring.scale.setScalar(1 + Math.sin(t * 4) * 0.08 * k);
        }
        renderer.render(scene, camera);
      };
      sync();
      frame();
      api.current = { sync, zoom };
      setReady(true);

      cleanup = () => {
        cancelAnimationFrame(raf);
        ro.disconnect();
        canvas.removeEventListener("wheel", onWheel);
        canvas.removeEventListener("pointerdown", onDown);
        canvas.removeEventListener("pointermove", onMove);
        canvas.removeEventListener("pointerup", onUp);
        api.current = null;
        scene.traverse((o) => {
          const m = o as import("three").Mesh;
          if (m.isMesh && mira && isInside(o, mira)) {
            m.geometry?.dispose();
            const mats = Array.isArray(m.material) ? m.material : [m.material];
            for (const x of mats) {
              (x as import("three").MeshBasicMaterial).map?.dispose();
              x.dispose();
            }
          }
        });
        for (const x of owned) x.dispose();
        renderer.dispose();
        canvas.remove();
      };
      if (disposed) cleanup();
    })();

    return () => {
      disposed = true;
      cleanup();
    };
  }, []);

  return (
    <div className="relative h-full w-full">
      <div ref={host} className="h-full w-full" />
      {ready && (
        <div className="absolute right-3 bottom-3 flex flex-col gap-1">
          {[
            { label: zoomInLabel, f: 1.25, sign: "+" },
            { label: zoomOutLabel, f: 0.8, sign: "−" },
          ].map((b) => (
            <button
              key={b.sign}
              type="button"
              aria-label={b.label}
              title={b.label}
              onClick={() => api.current?.zoom(b.f)}
              className="flex size-9 items-center justify-center rounded-lg border border-line bg-surface/90 text-lg font-semibold text-ink hover:bg-raised"
            >
              {b.sign}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

function isInside(o: Object3D, root: Object3D): boolean {
  for (let p: Object3D | null = o; p; p = p.parent) if (p === root) return true;
  return false;
}

/** Shortens text with an ellipsis to fit `max` pixels in the canvas's current font. */
function fit(ctx: CanvasRenderingContext2D, text: string, max: number): string {
  if (ctx.measureText(text).width <= max) return text;
  let s = text;
  while (s.length > 1 && ctx.measureText(`${s}…`).width > max) s = s.slice(0, -1);
  return `${s}…`;
}
