(function installInflictionContextMenu(root) {
  function create({ document, window }) {
    const host = document.createElement("div");
    host.id = "appContextMenu";
    host.className = "app-context-menu hidden";
    host.setAttribute("role", "menu");
    host.tabIndex = -1;
    document.body.appendChild(host);

    let invoker = null;
    let closeOnNextClick = false;

    function close(restoreFocus = true) {
      if (host.classList.contains("hidden")) return;
      host.classList.add("hidden");
      host.replaceChildren();
      const previous = invoker;
      invoker = null;
      closeOnNextClick = false;
      if (restoreFocus && previous?.isConnected && typeof previous.focus === "function") {
        previous.focus({ preventScroll: true });
      }
    }

    function open({ items = [], x = 0, y = 0, label = "Aktionen", invoker: source = null } = {}) {
      close(false);
      invoker = source;
      host.setAttribute("aria-label", label);
      host.replaceChildren();
      for (const item of items) {
        if (item.show === false) continue;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "app-context-item" + (item.danger ? " danger" : "");
        button.setAttribute("role", "menuitem");
        button.textContent = String(item.label || "");
        button.disabled = Boolean(item.disabled);
        button.addEventListener("click", async () => {
          const run = item.run;
          close(true);
          if (typeof run === "function") await run();
        });
        button.addEventListener("keydown", (event) => {
          const enabled = [...host.querySelectorAll('[role="menuitem"]:not(:disabled)')];
          const index = enabled.indexOf(button);
          let next = null;
          if (event.key === "ArrowDown") next = enabled[(index + 1) % enabled.length];
          else if (event.key === "ArrowUp") next = enabled[(index - 1 + enabled.length) % enabled.length];
          else if (event.key === "Home") next = enabled[0];
          else if (event.key === "End") next = enabled.at(-1);
          else if (event.key === "Escape") {
            event.preventDefault();
            close(true);
            return;
          } else if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            button.click();
            return;
          } else return;
          event.preventDefault();
          next?.focus();
        });
        host.appendChild(button);
      }
      host.classList.remove("hidden");
      const pad = 8;
      const rect = host.getBoundingClientRect();
      const width = rect.width || 210;
      const height = rect.height || host.querySelectorAll('[role="menuitem"]').length * 38 + 12;
      host.style.left = `${Math.max(pad, Math.min(Number(x) || 0, window.innerWidth - width - pad))}px`;
      host.style.top = `${Math.max(pad, Math.min(Number(y) || 0, window.innerHeight - height - pad))}px`;
      host.querySelector('[role="menuitem"]:not(:disabled)')?.focus({ preventScroll: true });
      closeOnNextClick = true;
    }

    document.addEventListener("pointerdown", (event) => {
      if (closeOnNextClick && !host.contains(event.target)) close(true);
    }, true);
    host.addEventListener("focusout", () => {
      queueMicrotask(() => {
        if (closeOnNextClick && !host.contains(document.activeElement)) close(false);
      });
    });
    document.addEventListener("scroll", () => close(true), true);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !host.classList.contains("hidden")) {
        event.preventDefault();
        close(true);
      }
    }, true);
    window.addEventListener("resize", () => close(true));

    return { open, close, element: host, isOpen: () => !host.classList.contains("hidden") };
  }

  root.InflictionContextMenu = { create };
})(window);
