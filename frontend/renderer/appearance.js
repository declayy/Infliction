(() => {
  const COLOR_TOKENS = [
    ["Surfaces", "void", "Tiefster Hintergrund"], ["Surfaces", "abyss", "Hintergrund"],
    ["Surfaces", "crypt", "Flächen"], ["Surfaces", "grave", "Erhöhte Flächen"],
    ["Surfaces", "tomb", "Bedienelemente"], ["Surfaces", "shroud", "Aktive Flächen"],
    ["Akzente", "violet", "Akzent"], ["Akzente", "violet-hot", "Heller Akzent"],
    ["Akzente", "violet-pale", "Heller Textakzent"], ["Akzente", "violet-dead", "Gedämpfter Akzent"],
    ["Akzente", "violet-rot", "Sekundärer Akzent"], ["Text", "ash", "Standardtext"],
    ["Text", "bone", "Heller Text"], ["Text", "corpse", "Gedämpfter Text"],
    ["Text", "dead", "Dunkler Text"], ["Text", "ink", "Editor-Text"],
    ["Status", "blood", "Fehler"], ["Status", "rot", "Warnakzent"],
    ["Status", "blood-hot", "Heller Fehler"], ["Status", "blood-pale", "Fehlertext"],
    ["Status", "ok", "Erfolg"], ["Status", "ok-hot", "Heller Erfolg"],
    ["Status", "ok-pale", "Erfolgstext"], ["Status", "warn", "Warnung"],
    ["Status", "warn-hot", "Heller Warnhinweis"], ["Status", "cold", "Info"],
    ["Status", "cold-pale", "Info-Text"],
    ["Kanten", "line", "Rahmen"], ["Kanten", "line-soft", "Leichte Rahmen"],
  ];

  const PRESETS = {
    gothic: {
      void: "#08080b", abyss: "#0b0a0d", crypt: "#0d0c11", grave: "#131217", tomb: "#19171c", shroud: "#201d23",
      violet: "#a69aa1", "violet-hot": "#c1b4b8", "violet-pale": "#e8e3e5", "violet-dead": "#665a60", "violet-rot": "#71343d",
      ash: "#a8a0a4", bone: "#e8e3e5", corpse: "#746c70", dead: "#4e484c", ink: "#e8e3e5",
      blood: "#71343d", rot: "#54272e", "blood-hot": "#c18b90", "blood-pale": "#dec1c2",
      ok: "#77776d", "ok-hot": "#b5b29f", "ok-pale": "#d0ccba", warn: "#90764f", "warn-hot": "#b79a70",
      cold: "#68656b", "cold-pale": "#c3bfc1", line: "#302c32", "line-soft": "#211e23",
    },
    monochrome: {
      void: "#050607", abyss: "#090b0d", crypt: "#111417", grave: "#181c20", tomb: "#20252a", shroud: "#2b3137",
      violet: "#a2a5ab", "violet-hot": "#d1d3d7", "violet-pale": "#ececef", "violet-dead": "#656b72", "violet-rot": "#484e55",
      ash: "#aeb3b8", bone: "#e3e5e7", corpse: "#7e858b", dead: "#596168", ink: "#e3e5e7",
      blood: "#a85555", rot: "#765356", "blood-hot": "#d899a6", "blood-pale": "#eadce0",
      ok: "#629377", "ok-hot": "#9bb8a7", "ok-pale": "#bbcfc1", warn: "#b18c53", "warn-hot": "#ddceb0",
      cold: "#788d9d", "cold-pale": "#b7c5cd", line: "#30363c", "line-soft": "#22272c",
    },
    blood: {
      void: "#0d080a", abyss: "#100a0d", crypt: "#140c10", grave: "#1a1014", tomb: "#211419", shroud: "#2a171d",
      violet: "#bd5961", "violet-hot": "#df7c83", "violet-pale": "#f0c4c6", "violet-dead": "#722f38", "violet-rot": "#722c38",
      ash: "#b4a1a4", bone: "#f0e4e5", corpse: "#816d72", dead: "#5b484c", ink: "#f0e4e5",
      blood: "#a33a48", rot: "#662731", "blood-hot": "#e09da2", "blood-pale": "#f1c8ca",
      ok: "#77776d", "ok-hot": "#b5b29f", "ok-pale": "#d0ccba", warn: "#90764f", "warn-hot": "#b79a70",
      cold: "#68656b", "cold-pale": "#c3bfc1", line: "#3d2229", "line-soft": "#28191d",
    },
    glacier: {
      void: "#090a0c", abyss: "#0d0e11", crypt: "#101114", grave: "#17181b", tomb: "#1d1e21", shroud: "#242528",
      violet: "#b4adb0", "violet-hot": "#d0c8ca", "violet-pale": "#ece8e9", "violet-dead": "#70686c", "violet-rot": "#665b61",
      ash: "#aaa4a6", bone: "#e8e5e6", corpse: "#797276", dead: "#514c4f", ink: "#e8e5e6",
      blood: "#704048", rot: "#4d353b", "blood-hot": "#c3a0a3", "blood-pale": "#e4d2d3",
      ok: "#858579", "ok-hot": "#bbb9a9", "ok-pale": "#d7d4c8", warn: "#927c5b", "warn-hot": "#bca788",
      cold: "#7b7779", "cold-pale": "#cbc6c8", line: "#343438", "line-soft": "#252529",
    },
  };
  PRESETS.violet = {
    ...PRESETS.gothic,
    abyss: "#0c0911", crypt: "#100c16", grave: "#191321", tomb: "#241b2e", shroud: "#30263a",
    violet: "#9c81b4", "violet-hot": "#c1a5d5", "violet-pale": "#e7dced", "violet-dead": "#665274", "violet-rot": "#4d365a",
    ash: "#b0a5b5", bone: "#e7dced", corpse: "#796e7e", dead: "#514858", ink: "#e7dced",
    blood: "#68465f", rot: "#493344", "blood-hot": "#bc91b0", "blood-pale": "#dfc4d8", line: "#392c41", "line-soft": "#271f2d",
  };
  PRESETS.sepia = {
    ...PRESETS.gothic,
    abyss: "#100d0a", crypt: "#15110d", grave: "#201912", tomb: "#2a2118", shroud: "#352a1e",
    violet: "#ae8b62", "violet-hot": "#d1ad7f", "violet-pale": "#ead8bd", "violet-dead": "#70573d", "violet-rot": "#59442e",
    ash: "#b6a68f", bone: "#ead8bd", corpse: "#81715c", dead: "#594d3d", ink: "#ead8bd",
    blood: "#76523a", rot: "#513927", "blood-hot": "#c39b72", "blood-pale": "#e0c5a3", line: "#403326", "line-soft": "#2b231b",
  };

  const PRESET_PROFILES = {
    gothic: { surfaces: { sidebar: 80, editor: 46, chat: 80, studio: 90 }, overlayOpacity: 22, borderWidth: 1, radius: 8, edgeFinish: "Soft glass", edgeColor: "#51454b", effects: { aurora: true, sigil: false, glow: true, grain: false, motes: true, depth: true, intensity: 55 } },
    blood: { surfaces: { sidebar: 88, editor: 62, chat: 94, studio: 95 }, overlayOpacity: 42, borderWidth: 1.5, radius: 5, edgeFinish: "Glow edge", edgeColor: "#742c35", effects: { aurora: false, sigil: true, glow: true, grain: true, motes: true, depth: false, intensity: 76 } },
    glacier: { surfaces: { sidebar: 78, editor: 42, chat: 78, studio: 91 }, overlayOpacity: 34, borderWidth: 1, radius: 3, edgeFinish: "Sharp line", edgeColor: "#77777d", effects: { aurora: true, sigil: false, glow: false, grain: false, motes: false, depth: false, intensity: 28 } },
    monochrome: { surfaces: { sidebar: 84, editor: 58, chat: 86, studio: 94 }, overlayOpacity: 36, borderWidth: 1, radius: 2, edgeFinish: "Sharp line", edgeColor: "#45484c", effects: { aurora: false, sigil: true, glow: false, grain: true, motes: false, depth: true, intensity: 42 } },
    violet: { surfaces: { sidebar: 86, editor: 52, chat: 90, studio: 96 }, overlayOpacity: 32, borderWidth: 1.5, radius: 7, edgeFinish: "Glow edge", edgeColor: "#5b4268", effects: { aurora: true, sigil: true, glow: true, grain: true, motes: true, depth: true, intensity: 66 } },
    sepia: { surfaces: { sidebar: 88, editor: 60, chat: 86, studio: 94 }, overlayOpacity: 44, borderWidth: 1, radius: 4, edgeFinish: "Hand-drawn", edgeColor: "#65513b", effects: { aurora: false, sigil: true, glow: false, grain: true, motes: false, depth: false, intensity: 35 } },
  };

  const DEFAULTS = {
    schemaVersion: 5,
    preset: "gothic",
    colors: { ...PRESETS.gothic },
    backgroundImage: "",
    backgroundOpacity: 100,
    backgroundBlur: 0,
    overlayOpacity: 22,
    surfaces: { sidebar: 80, editor: 46, chat: 80, studio: 90 },
    borderWidth: 1,
    radius: 8,
    edges: Object.fromEntries(["explorer", "editor", "studio", "topbar"].map((area) => [area, { color: "#51454b", width: 1, radius: 0 }])),
    edgeFinish: "Soft glass",
    effects: { aurora: true, sigil: false, glow: true, grain: false, motes: true, depth: true, intensity: 55 },
  };
  const LEGACY_DEFAULT_SURFACES = [
    { sidebar: 82, editor: 48, chat: 80, studio: 82 },
    { sidebar: 92, editor: 96, chat: 93 },
    { sidebar: 88, editor: 72, chat: 86 },
  ];
  const MAX_IMAGE_SOURCE = 16 * 1024 * 1024;
  const MAX_IMAGE_DATA_URL = 1_572_864;
  const ALLOWED_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
  const clamp = (value, min, max, fallback) => {
    const number = Number(value);
    return Number.isFinite(number) ? Math.min(max, Math.max(min, number)) : fallback;
  };
  const validColor = (value) => typeof value === "string" && /^#[\da-f]{6}$/i.test(value);
  const validImage = (value) => typeof value === "string"
    && value.length <= MAX_IMAGE_DATA_URL
    && /^data:image\/(?:png|jpeg|webp);base64,[\da-z+/]+=*$/i.test(value);

  function normalize(value) {
    const source = value && typeof value === "object" && !Array.isArray(value) ? value : {};
    const preset = Object.hasOwn(PRESETS, source.preset) || source.preset === "custom" ? source.preset : "gothic";
    const profile = PRESET_PROFILES[preset] || PRESET_PROFILES.gothic;
    const colors = { ...(PRESETS[preset] || PRESETS.gothic) };
    if (source.colors && typeof source.colors === "object" && !Array.isArray(source.colors)) {
      for (const [, token] of COLOR_TOKENS) {
        if (validColor(source.colors[token])) colors[token] = source.colors[token].toLowerCase();
      }
    }
    const surfaces = source.surfaces && typeof source.surfaces === "object" ? source.surfaces : {};
    const legacy = Number(source.schemaVersion || 1) < DEFAULTS.schemaVersion;
    const surfaceValue = (area) => {
      const raw = surfaces[area];
      const fallback = profile.surfaces[area];
      if (raw === undefined || raw === null || raw === "") return fallback;
      if (legacy && LEGACY_DEFAULT_SURFACES.some((defaults) => Number(raw) === defaults[area])) return fallback;
      return Math.round(clamp(raw, 10, 100, fallback));
    };
    return {
      schemaVersion: DEFAULTS.schemaVersion,
      preset,
      colors,
      backgroundImage: validImage(source.backgroundImage) ? source.backgroundImage : "",
      backgroundOpacity: Math.round(clamp(
        legacy && [38, 55, 72].includes(Number(source.backgroundOpacity)) ? DEFAULTS.backgroundOpacity : source.backgroundOpacity,
        0, 100, DEFAULTS.backgroundOpacity,
      )),
      backgroundBlur: Math.round(clamp(source.backgroundBlur, 0, 20, DEFAULTS.backgroundBlur)),
      overlayOpacity: Math.round(clamp(source.overlayOpacity, 0, 100, profile.overlayOpacity)),
      surfaces: {
        sidebar: surfaceValue("sidebar"),
        editor: surfaceValue("editor"),
        chat: surfaceValue("chat"),
        studio: surfaceValue("studio"),
      },
      borderWidth: Math.round(clamp(source.borderWidth, 0, 3, profile.borderWidth) * 2) / 2,
      radius: Math.round(clamp(source.radius, 0, 24, profile.radius)),
      edgeFinish: ["Soft glass", "Sharp line", "Glow edge", "Hand-drawn"].includes(source.edgeFinish) ? source.edgeFinish : profile.edgeFinish,
      edges: Object.fromEntries(Object.keys(DEFAULTS.edges).map((area) => {
        const edge = source.edges?.[area] && typeof source.edges[area] === "object" ? source.edges[area] : {};
        return [area, {
          color: validColor(edge.color) ? edge.color.toLowerCase() : profile.edgeColor,
          width: Math.round(clamp(edge.width, 0, 4, DEFAULTS.edges[area].width) * 2) / 2,
          radius: Math.round(clamp(edge.radius, 0, 24, DEFAULTS.edges[area].radius)),
        }];
      })),
      effects: {
        aurora: typeof source.effects?.aurora === "boolean" ? source.effects.aurora : profile.effects.aurora,
        sigil: typeof source.effects?.sigil === "boolean" ? source.effects.sigil : profile.effects.sigil,
        glow: typeof source.effects?.glow === "boolean" ? source.effects.glow : profile.effects.glow,
        grain: typeof source.effects?.grain === "boolean" ? source.effects.grain : profile.effects.grain,
        motes: typeof source.effects?.motes === "boolean" ? source.effects.motes : profile.effects.motes,
        depth: typeof source.effects?.depth === "boolean" ? source.effects.depth : profile.effects.depth,
        intensity: Math.round(clamp(source.effects?.intensity, 0, 100, profile.effects.intensity)),
      },
    };
  }

  function create({ settings, persistSettings, getMonaco, refreshMonaco }) {
    settings.appearance = normalize(settings.appearance);
    const appearance = settings.appearance;

    function apply() {
      const root = document.documentElement;
      for (const [, token] of COLOR_TOKENS) root.style.setProperty(`--${token}`, appearance.colors[token]);
      root.style.setProperty("--background-dim", "60%");
      root.style.setProperty("--wall-alpha", `${appearance.backgroundOpacity / 100}`);
      root.style.setProperty("--wall-blur", `${appearance.backgroundBlur}px`);
      root.style.setProperty("--overlay-top-alpha", `${Math.round(appearance.overlayOpacity * 0.72)}%`);
      root.style.setProperty("--overlay-bottom-alpha", `${appearance.overlayOpacity}%`);
      root.style.setProperty("--sidebar-alpha", `${appearance.surfaces.sidebar}%`);
      root.style.setProperty("--editor-alpha", `${appearance.surfaces.editor}%`);
      root.style.setProperty("--chat-alpha", `${appearance.surfaces.chat}%`);
      root.style.setProperty("--studio-alpha", `${appearance.surfaces.studio}%`);
      root.style.setProperty("--user-border-width", `${appearance.borderWidth}px`);
      root.style.setProperty("--user-radius", `${appearance.radius}px`);
      for (const [area, edge] of Object.entries(appearance.edges)) {
        root.style.setProperty(`--${area}-edge-color`, edge.color);
        root.style.setProperty(`--${area}-edge-width`, `${edge.width}px`);
        root.style.setProperty(`--${area}-edge-radius`, `${edge.radius}px`);
      }
      root.style.setProperty("--art-power", `${appearance.effects.intensity / 100}`);
      root.style.setProperty("--glow-strength", `${appearance.effects.intensity / 100}`);
      document.body.dataset.edgeFinish = appearance.edgeFinish;
      for (const [effect, enabled] of Object.entries(appearance.effects)) {
        if (effect !== "intensity") document.body.classList.toggle(`art-${effect}`, Boolean(enabled));
      }
      if (appearance.backgroundImage) {
        root.style.setProperty("--appearance-background-art", `url("${appearance.backgroundImage}")`);
        document.body.classList.add("has-background-art");
      } else {
        root.style.removeProperty("--appearance-background-art");
        document.body.classList.remove("has-background-art");
      }
      syncControls();
      const monaco = getMonaco?.();
      if (monaco) refreshMonaco?.(monaco, appearance.colors, appearance.surfaces.editor);
    }

    function syncControls() {
      const preset = document.querySelector("#appearancePreset");
      if (preset) preset.value = appearance.preset;
      for (const button of document.querySelectorAll("[data-appearance-preset]")) {
        const selected = button.dataset.appearancePreset === appearance.preset;
        button.classList.toggle("active", selected);
        if (button.classList.contains("studio-preset")) button.setAttribute("aria-pressed", selected ? "true" : "false");
      }
      for (const input of document.querySelectorAll("[data-appearance-color]")) {
        input.value = appearance.colors[input.dataset.appearanceColor];
      }
      const backgroundOpacity = document.querySelector("#appearanceBackgroundOpacity");
      if (backgroundOpacity) backgroundOpacity.value = String(appearance.backgroundOpacity);
      const backgroundBlur = document.querySelector("#appearanceBackgroundBlur");
      if (backgroundBlur) backgroundBlur.value = String(appearance.backgroundBlur);
      const overlayOpacity = document.querySelector("#appearanceOverlayOpacity");
      if (overlayOpacity) overlayOpacity.value = String(appearance.overlayOpacity);
      const edgeFinish = document.querySelector("#appearanceEdgeFinish");
      if (edgeFinish) edgeFinish.value = appearance.edgeFinish;
      const effectIntensity = document.querySelector("#appearanceEffectIntensity");
      if (effectIntensity) effectIntensity.value = String(appearance.effects.intensity);
      for (const input of document.querySelectorAll("[data-appearance-surface]")) {
        input.value = String(appearance.surfaces[input.dataset.appearanceSurface]);
      }
      for (const input of document.querySelectorAll("[data-appearance-effect]")) {
        input.checked = Boolean(appearance.effects[input.dataset.appearanceEffect]);
      }
      for (const input of document.querySelectorAll("[data-appearance-edge]")) {
        const [area, property] = input.dataset.appearanceEdge.split(":");
        input.value = appearance.edges[area]?.[property] ?? input.value;
      }
      const borderWidth = document.querySelector("#appearanceBorderWidth");
      if (borderWidth) borderWidth.value = String(appearance.borderWidth);
      const radius = document.querySelector("#appearanceRadius");
      if (radius) radius.value = String(appearance.radius);
      const preview = document.querySelector("#appearanceBackgroundPreview");
      if (preview) {
        preview.src = appearance.backgroundImage;
        preview.classList.toggle("hidden", !appearance.backgroundImage);
      }
      document.querySelector(".studio-wall-default")?.classList.toggle("hidden", Boolean(appearance.backgroundImage));
      const backgroundName = document.querySelector("#appearanceBackgroundName");
      if (backgroundName) backgroundName.textContent = appearance.backgroundImage ? "Eigenes Hintergrundbild" : "Gothic portrait · monochrom";
      for (const output of document.querySelectorAll("[data-range-output]")) {
        const key = output.dataset.rangeOutput;
        const value = key === "backgroundOpacity" ? appearance.backgroundOpacity
          : key === "backgroundBlur" ? appearance.backgroundBlur
            : key === "overlayOpacity" ? appearance.overlayOpacity
            : key === "borderWidth" ? appearance.borderWidth
              : key === "radius" ? appearance.radius : appearance.effects.intensity;
        output.textContent = `${value}${["backgroundBlur", "borderWidth", "radius"].includes(key) ? "px" : "%"}`;
      }
      for (const output of document.querySelectorAll("[data-surface-output]")) {
        output.textContent = `${appearance.surfaces[output.dataset.surfaceOutput]}%`;
      }
      for (const output of document.querySelectorAll("[data-edge-output]")) {
        const [area, property] = output.dataset.edgeOutput.split(":");
        output.textContent = `${appearance.edges[area]?.[property] ?? 0}${property === "color" ? "" : "px"}`;
      }
    }

    function renderColors() {
      const host = document.querySelector("#appearanceColors");
      if (!host) return;
      let previousGroup = "";
      host.replaceChildren();
      for (const [group, token, label] of COLOR_TOKENS) {
        if (group !== previousGroup) {
          const heading = document.createElement("h4");
          heading.textContent = group;
          host.appendChild(heading);
          previousGroup = group;
        }
        const row = document.createElement("label");
        row.className = "appearance-color-row";
        row.textContent = label;
        const input = document.createElement("input");
        input.type = "color";
        input.dataset.appearanceColor = token;
        input.setAttribute("aria-label", `${label} ändern`);
        row.appendChild(input);
        host.appendChild(row);
      }
      syncControls();
    }

    function renderEdges() {
      const host = document.querySelector("#appearanceEdges");
      if (!host) return;
      const labels = { explorer: "Explorer", editor: "Editor", studio: "Design Studio", topbar: "Kopfzeile" };
      host.replaceChildren();
      for (const area of Object.keys(DEFAULTS.edges)) {
        const card = document.createElement("div");
        card.className = "studio-edge-card";
        const title = document.createElement("strong");
        title.textContent = labels[area];
        card.appendChild(title);
        for (const [property, label, type, max] of [
          ["color", "Rahmenfarbe", "color", null], ["width", "Stärke", "range", 4], ["radius", "Rundung", "range", 24],
        ]) {
          const row = document.createElement("label");
          row.textContent = label;
          const input = document.createElement("input");
          input.type = type === "range" ? "hidden" : type;
          input.dataset.appearanceEdge = `${area}:${property}`;
          if (type === "range") {
            input.min = "0";
            input.max = String(max);
            input.step = property === "width" ? "0.5" : "1";
            const output = document.createElement("output");
            output.dataset.edgeOutput = `${area}:${property}`;
            row.appendChild(output);
          }
          row.appendChild(input);
          card.appendChild(row);
        }
        host.appendChild(card);
      }
      syncControls();
    }

    function commit() {
      settings.appearance = appearance;
      persistSettings();
    }

    function applyPreset(name) {
      if (!Object.hasOwn(PRESETS, name)) return false;
      const profile = PRESET_PROFILES[name];
      appearance.preset = name;
      appearance.colors = { ...PRESETS[name] };
      appearance.surfaces = { ...profile.surfaces };
      appearance.overlayOpacity = profile.overlayOpacity;
      appearance.borderWidth = profile.borderWidth;
      appearance.radius = profile.radius;
      appearance.edgeFinish = profile.edgeFinish;
      appearance.effects = { ...profile.effects };
      for (const edge of Object.values(appearance.edges)) edge.color = profile.edgeColor;
      syncControls();
      apply();
      commit();
      return true;
    }

    async function encodeBackground(file) {
      if (!file || !ALLOWED_IMAGE_TYPES.has(file.type)) throw new Error("Bitte PNG, JPEG oder WebP auswählen.");
      if (!Number.isFinite(file.size) || file.size < 1 || file.size > MAX_IMAGE_SOURCE) {
        throw new Error("Das Bild muss kleiner als 16 MiB sein.");
      }
      if (typeof window.createImageBitmap !== "function") throw new Error("Bildimport wird von dieser Runtime nicht unterstützt.");
      const bitmap = await window.createImageBitmap(file);
      try {
        if (!bitmap.width || !bitmap.height) throw new Error("Das Bild ist ungültig oder leer.");
        const canvas = document.createElement("canvas");
        let scale = Math.min(1, 1920 / bitmap.width, 1200 / bitmap.height);
        for (let attempt = 0; attempt < 12; attempt += 1) {
          canvas.width = Math.max(1, Math.round(bitmap.width * scale));
          canvas.height = Math.max(1, Math.round(bitmap.height * scale));
          const context = canvas.getContext("2d", { alpha: false });
          if (!context) throw new Error("Das Bild konnte nicht verarbeitet werden.");
          context.fillStyle = appearance.colors.void;
          context.fillRect(0, 0, canvas.width, canvas.height);
          context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
          for (const quality of [0.82, 0.72, 0.62, 0.52]) {
            const result = canvas.toDataURL("image/jpeg", quality);
            if (result.length <= MAX_IMAGE_DATA_URL) return result;
          }
          scale *= 0.78;
        }
        throw new Error("Das Bild konnte nicht auf die erlaubte Größe verkleinert werden.");
      } finally {
        bitmap.close?.();
      }
    }

    function initialize() {
      renderColors();
      renderEdges();
      apply();
    }

    function bind() {
      document.querySelectorAll("[data-appearance-preset]").forEach((button) => {
        button.addEventListener("click", () => {
          const preset = document.querySelector("#appearancePreset");
          const name = button.dataset.appearancePreset;
          if (!preset || !Object.hasOwn(PRESETS, name)) return;
          preset.value = name;
          applyPreset(name);
        });
      });
      document.querySelector("#appearancePreset")?.addEventListener("change", (event) => {
        if (event.target.value === "custom") {
          appearance.preset = "custom";
          apply();
          commit();
          return;
        }
        applyPreset(event.target.value);
      });
      document.querySelector("#appearanceColors")?.addEventListener("input", (event) => {
        const token = event.target.dataset.appearanceColor;
        if (!token || !validColor(event.target.value)) return;
        appearance.preset = "custom";
        appearance.colors[token] = event.target.value.toLowerCase();
        apply();
        commit();
      });
      document.querySelector("#appearanceBackgroundOpacity")?.addEventListener("input", (event) => {
        appearance.backgroundOpacity = Math.round(clamp(event.target.value, 0, 100, DEFAULTS.backgroundOpacity));
        apply();
        commit();
      });
      document.querySelector("#appearanceBackgroundBlur")?.addEventListener("input", (event) => {
        appearance.backgroundBlur = Math.round(clamp(event.target.value, 0, 20, DEFAULTS.backgroundBlur));
        apply();
        commit();
      });
      document.querySelector("#appearanceOverlayOpacity")?.addEventListener("input", (event) => {
        appearance.overlayOpacity = Math.round(clamp(event.target.value, 0, 100, DEFAULTS.overlayOpacity));
        apply();
        commit();
      });
      document.querySelector("#appearanceEdgeFinish")?.addEventListener("change", (event) => {
        if (!["Soft glass", "Sharp line", "Glow edge", "Hand-drawn"].includes(event.target.value)) return;
        appearance.edgeFinish = event.target.value;
        apply();
        commit();
      });
      document.querySelector("#appearanceSurfaces")?.addEventListener("input", (event) => {
        const area = event.target.dataset.appearanceSurface;
        if (!Object.hasOwn(appearance.surfaces, area)) return;
        appearance.surfaces[area] = Math.round(clamp(event.target.value, 10, 100, DEFAULTS.surfaces[area]));
        apply();
        commit();
      });
      document.querySelector("#appearanceEffects")?.addEventListener("change", (event) => {
        const effect = event.target.dataset.appearanceEffect;
        if (!effect || !(effect in DEFAULTS.effects)) return;
        appearance.effects[effect] = event.target.checked;
        apply();
        commit();
      });
      document.querySelector("#appearanceEffectIntensity")?.addEventListener("input", (event) => {
        appearance.effects.intensity = Math.round(clamp(event.target.value, 0, 100, DEFAULTS.effects.intensity));
        apply();
        commit();
      });
      document.querySelector("#appearanceEdges")?.addEventListener("input", (event) => {
        const [area, property] = (event.target.dataset.appearanceEdge || "").split(":");
        if (!appearance.edges[area] || !["color", "width", "radius"].includes(property)) return;
        appearance.edges[area][property] = property === "color"
          ? (validColor(event.target.value) ? event.target.value.toLowerCase() : appearance.edges[area][property])
          : Math.round(clamp(event.target.value, 0, property === "width" ? 4 : 24, 0) * (property === "width" ? 2 : 1)) / (property === "width" ? 2 : 1);
        apply();
        commit();
      });
      document.querySelector("#appearanceBorderWidth")?.addEventListener("input", (event) => {
        appearance.borderWidth = Math.round(clamp(event.target.value, 0, 3, DEFAULTS.borderWidth) * 2) / 2;
        apply();
        commit();
      });
      document.querySelector("#appearanceRadius")?.addEventListener("input", (event) => {
        appearance.radius = Math.round(clamp(event.target.value, 0, 24, DEFAULTS.radius));
        apply();
        commit();
      });
      const fileInput = document.querySelector("#appearanceBackgroundInput");
      document.querySelector("#appearanceChooseBackground")?.addEventListener("click", () => fileInput?.click());
      fileInput?.addEventListener("change", async () => {
        const file = fileInput.files?.[0];
        if (!file) return;
        const status = document.querySelector("#appearanceImageStatus");
        try {
          appearance.backgroundImage = await encodeBackground(file);
          if (status) status.textContent = "Hintergrund gespeichert.";
          apply();
          commit();
        } catch (error) {
          if (status) status.textContent = error?.message || "Bild konnte nicht geladen werden.";
        } finally {
          fileInput.value = "";
        }
      });
      document.querySelector("#appearanceClearBackground")?.addEventListener("click", () => {
        appearance.backgroundImage = "";
        const status = document.querySelector("#appearanceImageStatus");
        if (status) status.textContent = "Hintergrund entfernt.";
        apply();
        commit();
      });
      const dropzone = document.querySelector("#appearanceDropzone");
      dropzone?.addEventListener("dragover", (event) => {
        event.preventDefault();
        dropzone.classList.add("dragover");
      });
      dropzone?.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
      dropzone?.addEventListener("drop", async (event) => {
        event.preventDefault();
        dropzone.classList.remove("dragover");
        const file = event.dataTransfer?.files?.[0];
        if (!file) return;
        const status = document.querySelector("#appearanceImageStatus");
        try {
          appearance.backgroundImage = await encodeBackground(file);
          if (status) status.textContent = "Hintergrund gespeichert.";
          apply();
          commit();
        } catch (error) {
          if (status) status.textContent = error?.message || "Bild konnte nicht geladen werden.";
        }
      });
      document.querySelector("#appearanceExport")?.addEventListener("click", () => {
        const blob = new Blob([JSON.stringify(appearance, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = "infliction-design.json";
        link.click();
        URL.revokeObjectURL(url);
      });
      document.querySelector("#appearanceReset")?.addEventListener("click", () => {
        Object.assign(appearance, normalize(DEFAULTS));
        apply();
        commit();
      });
      document.querySelectorAll("[data-design-scroll]").forEach((button) => {
        button.addEventListener("click", () => {
          document.querySelectorAll("[data-design-scroll]").forEach((tab) => {
            const selected = tab === button;
            tab.classList.toggle("active", selected);
            tab.setAttribute("aria-pressed", selected ? "true" : "false");
          });
          document.querySelectorAll("#appearanceEditor > .studio-section").forEach((section) => {
            section.hidden = section.id !== button.dataset.designScroll;
          });
          document.querySelector("#appearanceEditor")?.scrollTo({ top: 0, behavior: "smooth" });
        });
      });
    }

    function setNumeric(key, value) {
      if (!Number.isFinite(value)) return false;
      const ranges = { radius:[0,24,1], borderWidth:[0,3,.5], backgroundOpacity:[0,100,1],
        backgroundBlur:[0,20,1], overlayOpacity:[0,100,1], intensity:[0,100,1] };
      const parts = key.split(".");
      if (parts[0] !== "appearance") return false;
      let owner, property, range;
      if (parts.length === 2 && Object.hasOwn(ranges, parts[1])) {
        property = parts[1]; owner = property === "intensity" ? appearance.effects : appearance; range = ranges[property];
      } else if (parts.length === 3 && parts[1] === "surface" && Object.hasOwn(appearance.surfaces, parts[2])) {
        owner = appearance.surfaces; property = parts[2]; range = [10,100,1];
      } else if (parts.length === 4 && parts[1] === "edge" && Object.hasOwn(appearance.edges, parts[2]) &&
        ["width","radius"].includes(parts[3])) {
        owner = appearance.edges[parts[2]]; property = parts[3]; range = property === "width" ? [0,4,.5] : [0,24,1];
      } else return false;
      const [min,max,step] = range;
      owner[property] = Math.round(Math.max(min, Math.min(max, value)) / step) * step;
      syncControls(); apply(); commit();
      return true;
    }

    return { initialize, bind, apply, setNumeric };
  }

  window.InflictionAppearance = { create, normalize, presets: PRESETS, tokens: COLOR_TOKENS, profiles: PRESET_PROFILES };
})();
