// 3D model viewer: rotate, zoom, hover to see part names, explode and isolate. Tapping or clicking
// a part explains it; zooming in on a part (scroll or pinch) explains the part being zoomed into
// once the zoom stops; double-tapping or double-clicking flies the camera to that part.
// three.js is bundled locally (static/vendor/three-bundle.js), so nothing is loaded from other websites.
import { GLTFLoader, OBJLoader, OrbitControls, STLLoader, THREE } from "./vendor/three-bundle.js";

// Names that export tools give automatically and that say nothing about the part.
const GENERIC_NAME = new RegExp("^(?:" + [
  "mesh", "object", "obj", "node", "group", "geometry", "geo", "default", "defaultmaterial", "material", "mat",
  "polysurface", "polysurf", "pcube", "psphere", "pcylinder", "pplane", "cube", "sphere", "cylinder", "plane", "cone",
  "torus", "box", "solid", "body", "part", "scene", "root", "rootnode", "model", "primitive", "shape", "surface",
  "untitled", "sketchfab model", "gltf scene", "collada", "fbx", "lambert", "phong", "blinn", "standard", "texture",
  "tripo", "meshy", "stl", "obj file", "export",
].join("|") + ")?(?:[\\s_.:#-]*(?:\\d+|[a-f0-9]{6,}))*[\\s_.:-]*$", "i");

export function prettyName(raw) {
  const name = String(raw || "").replace(/[_]+/g, " ").replace(/\.\d+$/, "").replace(/\s+/g, " ").trim();
  if (!name || name.length > 60 || GENERIC_NAME.test(name) || /^[0-9a-f-]{16,}$/i.test(name)) return "";
  return name;
}

// What this spot is called in the file. A mesh that is the whole model (a scan or a single-piece
// file, often named after the model, e.g. "human-head") is not a part, so its own name is not
// used; a material group on it can still name the surface ("Teeth", "Windscreen"). The walk up the
// tree stops below the model's root, whose name is the model's, not a part's.
function partName(mesh, found = null, root = null) {
  const material = found && Array.isArray(mesh?.material) && found.face ? mesh.material[found.face.materialIndex] : null;
  const fromMaterial = prettyName(material?.name);
  if (mesh?.userData?.whole) return fromMaterial;
  let node = mesh;
  while (node && node !== root && node.parent) {
    const name = prettyName(node.name);
    if (name) return name;
    node = node.parent;
  }
  return fromMaterial;
}

export const CLOSE_ZOOM = 0.6; // zoomed in this close (share of the starting distance) = "looking at a part"
const ZOOM_SETTLE_MS = 700; // the zoom has stopped when nothing changed for this long
const DOUBLE_TAP_MS = 320;

export function createViewer(container, { onHover = () => {}, onSelect = () => {}, onPick = () => {} } = {}) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  container.innerHTML = "";
  container.appendChild(renderer.domElement);
  renderer.domElement.setAttribute("tabindex", "0");
  renderer.domElement.setAttribute("aria-label", "3D model. Drag to turn, scroll or pinch to zoom.");

  const scene = new THREE.Scene();
  scene.background = new THREE.Color("#F4F6F8");
  scene.add(new THREE.HemisphereLight("#ffffff", "#8a96a3", 1.6));
  const key = new THREE.DirectionalLight("#ffffff", 2.2);
  key.position.set(3, 5, 4);
  scene.add(key);
  const rim = new THREE.DirectionalLight("#ffffff", 0.8);
  rim.position.set(-4, 2, -3);
  scene.add(rim);

  const camera = new THREE.PerspectiveCamera(40, 1, 0.01, 1000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.zoomToCursor = true; // scroll and pinch zoom into the spot under the pointer or fingers
  controls.listenToKeyEvents(renderer.domElement); // arrow keys pan when the model has focus

  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const state = {
    root: null, meshes: [], size: 1, center: new THREE.Vector3(), hovered: null, selected: null,
    explode: 0, marker: null, homeDistance: 1, disposed: false, flight: null, lastKey: "", triangles: 0,
  };

  function resize() {
    const width = container.clientWidth || 800;
    const height = container.clientHeight || 520;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  }
  const observer = new ResizeObserver(resize);
  observer.observe(container);
  resize();

  function loop() {
    if (state.disposed) return;
    if (state.flight) fly();
    controls.update();
    renderer.render(scene, camera);
    requestAnimationFrame(loop);
  }
  loop();

  function highlight(mesh, colour) {
    if (!mesh) return;
    const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
    materials.forEach((material) => {
      if (material && material.emissive) material.emissive.set(colour);
    });
  }

  function refreshHighlights(show = true) {
    state.meshes.forEach((mesh) => highlight(mesh, "#000000"));
    if (!show) return;
    // The whole model is never tinted: on a single-piece model the marker shows the spot instead.
    if (state.hovered && state.hovered !== state.selected && !state.hovered.userData.whole) highlight(state.hovered, "#1d4f7a");
    if (state.selected && !state.selected.userData.whole) highlight(state.selected, "#b4561b");
  }

  function prepare(object) {
    // Own materials per mesh so highlighting one part never lights up another.
    object.traverse((child) => {
      if (!child.isMesh) return;
      const own = (material) => {
        const copy = material && material.isMeshStandardMaterial ? material.clone()
          : new THREE.MeshStandardMaterial({ color: material?.color || "#c9cfd6", map: material?.map || null,
            roughness: 0.6, metalness: 0.05 });
        copy.side = THREE.DoubleSide;
        copy.name = material?.name || ""; // material-group names can name the surface ("Enamel")
        return copy;
      };
      child.material = Array.isArray(child.material) ? child.material.map(own) : own(child.material);
      const geometry = child.geometry;
      state.triangles += geometry ? (geometry.index ? geometry.index.count : geometry.attributes.position?.count || 0) / 3 : 0;
      state.meshes.push(child);
    });
    const box = new THREE.Box3().setFromObject(object);
    const size = box.getSize(new THREE.Vector3());
    state.size = Math.max(size.x, size.y, size.z) || 1;
    box.getCenter(state.center);
    object.updateMatrixWorld(true);
    const modelDiagonal = size.length() || 1;
    state.meshes.forEach((mesh) => {
      const meshBox = new THREE.Box3().setFromObject(mesh);
      mesh.userData.whole = state.meshes.length === 1 || meshBox.getSize(new THREE.Vector3()).length() >= 0.9 * modelDiagonal;
      const centre = meshBox.getCenter(new THREE.Vector3());
      mesh.userData.home = mesh.position.clone();
      mesh.userData.homeWorld = mesh.getWorldPosition(new THREE.Vector3());
      mesh.userData.direction = centre.sub(state.center);
    });
    scene.add(object);
    state.root = object;
    frame();
  }

  function frame() {
    const distance = state.size / (2 * Math.tan((camera.fov * Math.PI) / 360)) * 1.35;
    camera.near = state.size / 200;
    camera.far = state.size * 200;
    camera.position.copy(state.center).add(new THREE.Vector3(0.55, 0.35, 1).normalize().multiplyScalar(distance));
    camera.updateProjectionMatrix();
    controls.target.copy(state.center);
    controls.update();
    state.homeDistance = distance;
  }

  // Fly the camera so one part fills most of the view (double tap, or "Zoom to part").
  function flyTo(mesh) {
    const box = new THREE.Box3().setFromObject(mesh);
    if (box.isEmpty()) return;
    const centre = box.getCenter(new THREE.Vector3());
    const size = Math.max(...box.getSize(new THREE.Vector3()).toArray()) || state.size / 4;
    const distance = Math.max(size / (2 * Math.tan((camera.fov * Math.PI) / 360)) * 1.6, camera.near * 4);
    const direction = camera.position.clone().sub(controls.target).normalize();
    state.flight = {
      start: performance.now(), fromPos: camera.position.clone(), fromTarget: controls.target.clone(),
      toPos: centre.clone().add(direction.multiplyScalar(distance)), toTarget: centre,
    };
  }

  function fly() {
    const flight = state.flight;
    const t = Math.min(1, (performance.now() - flight.start) / 450);
    const ease = t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2;
    camera.position.lerpVectors(flight.fromPos, flight.toPos, ease);
    controls.target.lerpVectors(flight.fromTarget, flight.toTarget, ease);
    if (t >= 1) state.flight = null;
  }

  function zoomedIn() {
    return camera.position.distanceTo(controls.target) < state.homeDistance * CLOSE_ZOOM;
  }

  async function load(url, format) {
    const response = await fetch(url, { credentials: "same-origin" });
    if (!response.ok) throw new Error("The model file could not be opened.");
    const buffer = await response.arrayBuffer();
    if (format === "glb") {
      const gltf = await new GLTFLoader().parseAsync(buffer, "");
      prepare(gltf.scene);
    } else if (format === "stl") {
      const geometry = new STLLoader().parse(buffer);
      geometry.computeVertexNormals();
      const material = new THREE.MeshStandardMaterial({ color: geometry.hasAttribute("color") ? "#ffffff" : "#c9cfd6",
        vertexColors: geometry.hasAttribute("color"), roughness: 0.55 });
      prepare(new THREE.Mesh(geometry, material));
    } else {
      prepare(new OBJLoader().parse(new TextDecoder().decode(buffer)));
    }
    return { parts: partNames().length, meshes: state.meshes.length };
  }

  // Every distinct part name in the file (mesh and material-group names), for context.
  function partNames() {
    const names = new Set();
    state.meshes.forEach((mesh) => {
      const own = partName(mesh, null, state.root);
      if (own) names.add(own);
      (Array.isArray(mesh.material) ? mesh.material : []).forEach((material) => {
        const name = prettyName(material?.name);
        if (name) names.add(name);
      });
    });
    return [...names].slice(0, 60);
  }

  function hit(event) {
    const rect = renderer.domElement.getBoundingClientRect();
    if (!rect.width || !rect.height) return null;
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    return raycaster.intersectObjects(state.meshes.filter((mesh) => mesh.visible), false)[0] || null;
  }

  let lastMove = 0;
  renderer.domElement.addEventListener("pointermove", (event) => {
    const now = performance.now();
    if (now - lastMove < (state.triangles > 400_000 ? 160 : 40)) return; // big scans: fewer hover tests
    lastMove = now;
    const found = hit(event);
    const mesh = found ? found.object : null;
    if (mesh !== state.hovered) {
      state.hovered = mesh;
      refreshHighlights();
      onHover(found ? partName(mesh, found, state.root) : "", Boolean(mesh));
    }
  });

  // A tap is one finger (or the mouse) going down and up without moving; a pinch or a drag is not.
  const active = new Map(); // pointerId -> [x, y]
  let gesture = { start: null, moved: false, fingers: 0, at: 0 };
  let lastTap = { time: 0, mesh: null };
  let zoomAt = null; // where the last zoom was aimed (cursor, or the middle of the pinch)
  let settleTimer = null;

  function zoomSettles(point) {
    zoomAt = point;
    clearTimeout(settleTimer);
    settleTimer = setTimeout(() => {
      if (state.disposed || !zoomedIn() || !zoomAt) return;
      const found = hit(zoomAt) || hit(centreOfView());
      if (found) pick(found, "zoom");
    }, ZOOM_SETTLE_MS);
  }

  function centreOfView() {
    const rect = renderer.domElement.getBoundingClientRect();
    return { clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2 };
  }

  renderer.domElement.addEventListener("pointerdown", (event) => {
    active.set(event.pointerId, [event.clientX, event.clientY]);
    if (active.size === 1) gesture = { start: [event.clientX, event.clientY], moved: false, fingers: 1, at: performance.now() };
    gesture.fingers = Math.max(gesture.fingers, active.size);
  });
  renderer.domElement.addEventListener("pointermove", (event) => {
    if (!active.has(event.pointerId)) return;
    active.set(event.pointerId, [event.clientX, event.clientY]);
    if (gesture.start && Math.hypot(event.clientX - gesture.start[0], event.clientY - gesture.start[1]) > 6) gesture.moved = true;
    if (active.size === 2) {
      const [a, b] = [...active.values()];
      zoomAt = { clientX: (a[0] + b[0]) / 2, clientY: (a[1] + b[1]) / 2 };
    }
  });
  const release = (event) => {
    const wasPinch = active.size === 2 && gesture.fingers === 2;
    active.delete(event.pointerId);
    if (wasPinch && zoomAt) zoomSettles(zoomAt);
    if (active.size || event.type === "pointercancel") return;
    const tap = !gesture.moved && gesture.fingers === 1 && performance.now() - gesture.at < 600;
    if (!tap) return;
    const found = hit(event);
    if (!found) return;
    const now = performance.now();
    if (now - lastTap.time < DOUBLE_TAP_MS && lastTap.mesh === found.object) {
      flyTo(found.object);
      lastTap = { time: 0, mesh: null };
      return;
    }
    lastTap = { time: now, mesh: found.object };
    pick(found, "tap");
  };
  renderer.domElement.addEventListener("pointerup", release);
  renderer.domElement.addEventListener("pointercancel", release);
  renderer.domElement.addEventListener("wheel", (event) => zoomSettles({ clientX: event.clientX, clientY: event.clientY }),
    { passive: true });

  // The spot being explained: a named part counts as one spot; an unnamed single piece (a scan)
  // is split into a grid, so zooming to another region of it explains that region.
  function spotKey(found) {
    const name = partName(found.object, found, state.root);
    if (name) return `${found.object.uuid}:${name}`;
    // Spots are about a tenth of what is in view: far out, a region of the model; zoomed in, a
    // small detail. So "the same spot" means the same thing on a building, an insect or a molecule.
    const inView = 2 * camera.position.distanceTo(found.point) * Math.tan((camera.fov * Math.PI) / 360);
    const cell = Math.max(state.size * 0.01, Math.min(state.size * 0.15, inView * 0.1));
    const level = Math.round(Math.log2(state.size / cell));
    return `${found.object.uuid}:${level}:${["x", "y", "z"].map((axis) => Math.round(found.point[axis] / cell)).join(",")}`;
  }

  function pick(found, how) {
    const key = spotKey(found);
    if (how === "zoom" && key === state.lastKey) return; // still looking at the same part
    state.lastKey = key;
    state.selected = found.object;
    refreshHighlights();
    onSelect(partName(found.object, found, state.root));
    placeMarkerAndPick(found, key, how);
  }

  function placeMarkerAndPick(found, key, how) {
    if (state.marker) scene.remove(state.marker);
    // The same size on screen however close the camera is, so it never hides the part.
    const radius = camera.position.distanceTo(found.point) * Math.tan((camera.fov * Math.PI) / 360) * 0.035;
    const marker = new THREE.Group();
    marker.add(new THREE.Mesh(new THREE.SphereGeometry(radius, 20, 16),
      new THREE.MeshBasicMaterial({ color: "#e0242f", depthTest: false })));
    const ring = new THREE.Mesh(new THREE.RingGeometry(radius * 1.5, radius * 2.2, 32),
      new THREE.MeshBasicMaterial({ color: "#ffffff", side: THREE.DoubleSide, depthTest: false }));
    ring.lookAt(camera.position.clone().sub(found.point));
    marker.add(ring);
    marker.position.copy(found.point);
    marker.renderOrder = 999;
    marker.children.forEach((child) => { child.renderOrder = 999; });
    scene.add(marker);
    state.marker = marker;
    // The pictures sent for identifying the spot show the model as it is: no highlight tint and no
    // wireframe, which hides the surface.
    const wire = [];
    state.meshes.forEach((mesh) => (Array.isArray(mesh.material) ? mesh.material : [mesh.material])
      .forEach((material) => { wire.push([material, material.wireframe]); material.wireframe = false; }));
    refreshHighlights(false);
    const canvas = renderer.domElement;
    marker.visible = false; // the close-up shows the surface itself, with a thin ring round the spot
    renderer.render(scene, camera);
    const closeup = closeUp(canvas, found.point);
    marker.visible = true;
    renderer.render(scene, camera);
    const image = canvas.toDataURL("image/jpeg", 0.88);
    wire.forEach(([material, on]) => { material.wireframe = on; });
    refreshHighlights();
    onPick({ image, closeup, partHint: partName(found.object, found, state.root), key, how });
  }

  // A close-up of the area around the marker, so a small part can be seen clearly.
  function closeUp(canvas, point) {
    const spot = point.clone().project(camera);
    const x = ((spot.x + 1) / 2) * canvas.width;
    const y = ((1 - spot.y) / 2) * canvas.height;
    const side = Math.round(Math.min(canvas.width, canvas.height) * 0.32);
    const crop = document.createElement("canvas");
    crop.width = crop.height = 512;
    const context = crop.getContext("2d");
    context.fillStyle = "#F4F6F8";
    context.fillRect(0, 0, 512, 512);
    context.drawImage(canvas, x - side / 2, y - side / 2, side, side, 0, 0, 512, 512);
    context.lineWidth = 4;
    context.strokeStyle = "#ffffff";
    context.beginPath(); context.arc(256, 256, 30, 0, Math.PI * 2); context.stroke();
    context.lineWidth = 2;
    context.strokeStyle = "#e0242f";
    context.beginPath(); context.arc(256, 256, 30, 0, Math.PI * 2); context.stroke();
    return crop.toDataURL("image/jpeg", 0.9);
  }

  return {
    load,
    reset() {
      state.selected = null;
      state.lastKey = "";
      state.flight = null;
      state.meshes.forEach((mesh) => { mesh.visible = true; });
      this.setExplode(0);
      if (state.marker) { scene.remove(state.marker); state.marker = null; }
      refreshHighlights();
      frame();
    },
    setExplode(amount) {
      state.explode = amount;
      state.meshes.forEach((mesh) => {
        if (!amount || !mesh.parent) {
          mesh.position.copy(mesh.userData.home);
          return;
        }
        // Move the part outward in world space, then express that in its parent's space.
        const target = mesh.userData.homeWorld.clone()
          .add(mesh.userData.direction.clone().multiplyScalar(amount * 1.2));
        mesh.position.copy(mesh.parent.worldToLocal(target));
      });
    },
    isolate() {
      if (!state.selected) return false;
      state.meshes.forEach((mesh) => { mesh.visible = mesh === state.selected; });
      return true;
    },
    showAll() { state.meshes.forEach((mesh) => { mesh.visible = true; }); },
    setWireframe(on) {
      state.meshes.forEach((mesh) => (Array.isArray(mesh.material) ? mesh.material : [mesh.material])
        .forEach((material) => { material.wireframe = on; }));
    },
    focusSelected() {
      if (!state.selected) return false;
      flyTo(state.selected);
      return true;
    },
    turn(degrees) {
      const offset = camera.position.clone().sub(controls.target);
      offset.applyAxisAngle(new THREE.Vector3(0, 1, 0), (degrees * Math.PI) / 180);
      camera.position.copy(controls.target).add(offset);
    },
    zoom(factor) {
      const offset = camera.position.clone().sub(controls.target).multiplyScalar(factor);
      camera.position.copy(controls.target).add(offset);
      if (factor < 1) zoomSettles(centreOfView());
    },
    partCount: () => state.meshes.length,
    partNames,
    dispose() {
      state.disposed = true;
      clearTimeout(settleTimer);
      observer.disconnect();
      controls.dispose();
      renderer.dispose();
      container.innerHTML = "";
    },
  };
}
