// 3D model viewer: rotate, zoom, hover to see part names, explode, isolate, and point at a spot
// to ask what it is. three.js is bundled locally (static/vendor/three-bundle.js), so nothing is
// loaded from other websites.
import { GLTFLoader, OBJLoader, OrbitControls, STLLoader, THREE } from "./vendor/three-bundle.js";

const GENERIC_NAME = /^(mesh|object|node|group|geometry|defaultmaterial|polysurface|solid|body|part|scene|root|model)?[\s_.:-]*\d*$/i;

export function prettyName(raw) {
  const name = String(raw || "").replace(/[_]+/g, " ").replace(/\.\d+$/, "").replace(/\s+/g, " ").trim();
  return GENERIC_NAME.test(name) ? "" : name;
}

function partName(mesh) {
  let node = mesh;
  while (node) {
    const name = prettyName(node.name);
    if (name) return name;
    node = node.parent;
  }
  return "";
}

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
  controls.listenToKeyEvents(renderer.domElement); // arrow keys pan when the model has focus

  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  const state = {
    root: null, meshes: [], size: 1, center: new THREE.Vector3(), hovered: null, selected: null,
    explode: 0, askMode: false, marker: null, home: null, disposed: false,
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

  function refreshHighlights() {
    state.meshes.forEach((mesh) => highlight(mesh, "#000000"));
    if (state.hovered && state.hovered !== state.selected) highlight(state.hovered, "#1d4f7a");
    if (state.selected) highlight(state.selected, "#b4561b");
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
        return copy;
      };
      child.material = Array.isArray(child.material) ? child.material.map(own) : own(child.material);
      state.meshes.push(child);
    });
    const box = new THREE.Box3().setFromObject(object);
    const size = box.getSize(new THREE.Vector3());
    state.size = Math.max(size.x, size.y, size.z) || 1;
    box.getCenter(state.center);
    object.updateMatrixWorld(true);
    state.meshes.forEach((mesh) => {
      const centre = new THREE.Box3().setFromObject(mesh).getCenter(new THREE.Vector3());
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
    return { parts: state.meshes.map(partName).filter(Boolean).length, meshes: state.meshes.length };
  }

  function hit(event) {
    const rect = renderer.domElement.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    return raycaster.intersectObjects(state.meshes.filter((mesh) => mesh.visible), false)[0] || null;
  }

  let lastMove = 0;
  renderer.domElement.addEventListener("pointermove", (event) => {
    const now = performance.now();
    if (now - lastMove < 40) return;
    lastMove = now;
    const found = hit(event);
    const mesh = found ? found.object : null;
    if (mesh !== state.hovered) {
      state.hovered = mesh;
      refreshHighlights();
      onHover(mesh ? partName(mesh) : "", Boolean(mesh));
    }
  });

  let downAt = null;
  renderer.domElement.addEventListener("pointerdown", (event) => { downAt = [event.clientX, event.clientY]; });
  renderer.domElement.addEventListener("pointerup", (event) => {
    if (!downAt || Math.hypot(event.clientX - downAt[0], event.clientY - downAt[1]) > 5) return; // a drag
    const found = hit(event);
    if (!found) return;
    state.selected = found.object;
    refreshHighlights();
    onSelect(partName(found.object));
    if (state.askMode) placeMarkerAndPick(found);
  });

  function placeMarkerAndPick(found) {
    if (state.marker) scene.remove(state.marker);
    const radius = state.size * 0.012;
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
    // Leave the highlight off in the picture sent to the AI so colours stay true.
    const selected = state.selected;
    state.selected = null;
    refreshHighlights();
    renderer.render(scene, camera);
    const image = renderer.domElement.toDataURL("image/jpeg", 0.88);
    state.selected = selected;
    refreshHighlights();
    onPick({ image, partHint: partName(found.object) });
  }

  return {
    load,
    reset() {
      state.selected = null;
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
    setAskMode(on) {
      state.askMode = on;
      renderer.domElement.style.cursor = on ? "crosshair" : "";
    },
    turn(degrees) {
      const offset = camera.position.clone().sub(controls.target);
      offset.applyAxisAngle(new THREE.Vector3(0, 1, 0), (degrees * Math.PI) / 180);
      camera.position.copy(controls.target).add(offset);
    },
    zoom(factor) {
      const offset = camera.position.clone().sub(controls.target).multiplyScalar(factor);
      camera.position.copy(controls.target).add(offset);
    },
    partCount: () => state.meshes.length,
    dispose() {
      state.disposed = true;
      observer.disconnect();
      controls.dispose();
      renderer.dispose();
      container.innerHTML = "";
    },
  };
}
