(() => {
  "use strict";
  const script = document.currentScript;
  const root = new URL((script.dataset.siteRoot || ".") + "/", location.href);
  const themeButton = document.querySelector("#theme-toggle");
  const updateThemeLabel = () =>
    themeButton.setAttribute(
      "aria-label",
      document.documentElement.dataset.theme === "dark"
        ? "Use light theme"
        : "Use dark theme",
    );
  updateThemeLabel();
  themeButton.addEventListener("click", () => {
    const theme =
      document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem("plaineda-theme", theme);
    } catch (_) {
      /* Storage is optional. */
    }
    updateThemeLabel();
  });
  document.querySelector("#nav-toggle").addEventListener("click", (event) => {
    const open = document.querySelector("#sidebar").classList.toggle("open");
    event.currentTarget.setAttribute("aria-expanded", String(open));
  });
  document.querySelectorAll(".sidebar a").forEach((link) => {
    if (new URL(link.href).pathname === location.pathname) {
      link.classList.add("active");
      link.setAttribute("aria-current", "page");
      let section = link.closest("details");
      while (section) {
        section.open = true;
        section = section.parentElement.closest("details");
      }
      const sidebar = document.querySelector("#sidebar");
      sidebar.scrollTop = Math.max(
        0,
        link.offsetTop - sidebar.clientHeight / 2,
      );
    }
  });
  const toc = document.querySelector("#toc-list");
  document.querySelectorAll(".doc h2[id]").forEach((heading) => {
    const link = document.createElement("a");
    link.href = "#" + heading.id;
    link.textContent = heading.textContent;
    toc.append(link);
  });
  document.querySelectorAll(".listingblock").forEach((block) => {
    const code = block.querySelector("pre code");
    if (!code || !navigator.clipboard) return;
    const button = document.createElement("button");
    button.className = "copy-code";
    button.type = "button";
    button.textContent = "Copy";
    button.setAttribute("aria-label", "Copy code example");
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(code.textContent);
        button.textContent = "Copied";
      } catch (_) {
        button.textContent = "Select to copy";
      }
      setTimeout(() => {
        button.textContent = "Copy";
      }, 1700);
    });
    block.append(button);
  });
  document.querySelectorAll("table.tableblock").forEach((table) => {
    const wrapper = document.createElement("div");
    wrapper.className = "table-scroll";
    table.before(wrapper);
    wrapper.append(table);
  });
  const dialog = document.querySelector("#search-dialog");
  const input = document.querySelector("#search-input");
  const results = document.querySelector("#search-results");
  let index;
  let loading;
  const load = () =>
    (loading ||= fetch(new URL("_/search-index.json", root))
      .then((response) => {
        if (!response.ok) throw Error("Search index unavailable");
        return response.json();
      })
      .then((data) => {
        index = data;
        return data;
      }));
  const hint = (message) => {
    results.replaceChildren();
    const p = document.createElement("p");
    p.className = "search-hint";
    p.textContent = message;
    results.append(p);
  };
  const search = async () => {
    const query = input.value.trim().toLowerCase();
    if (query.length < 2) {
      hint("Enter at least two characters to search titles and content.");
      return;
    }
    try {
      if (!index) await load();
    } catch (_) {
      hint(
        "Search could not load. Open documentation with the PlainEDA docs command.",
      );
      return;
    }
    if (query !== input.value.trim().toLowerCase()) return;
    const tokens = query.split(/\s+/);
    const ranked = index
      .map((page) => {
        const title = page.title.toLowerCase();
        const text = page.text.toLowerCase();
        const score = tokens.every(
          (token) => title.includes(token) || text.includes(token),
        )
          ? tokens.reduce(
              (sum, token) => sum + (title.includes(token) ? 20 : 1),
              0,
            )
          : 0;
        return { page, score };
      })
      .filter((item) => item.score)
      .sort(
        (a, b) => b.score - a.score || a.page.title.localeCompare(b.page.title),
      )
      .slice(0, 18);
    results.replaceChildren();
    if (!ranked.length) {
      hint("No results. Try a shorter term or a domain name.");
      return;
    }
    ranked.forEach(({ page }) => {
      const link = document.createElement("a");
      link.className = "search-result";
      link.href = new URL(page.url, root);
      const title = document.createElement("strong");
      title.textContent = page.title;
      const excerpt = document.createElement("small");
      const found = page.text.toLowerCase().indexOf(tokens[0]);
      const start = Math.max(0, found - 65);
      excerpt.textContent =
        (start ? "…" : "") + page.text.slice(start, start + 175) + "…";
      link.append(title, excerpt);
      results.append(link);
    });
  };
  document.querySelector("#search-open").addEventListener("click", () => {
    dialog.showModal();
    input.focus();
    load().catch(() => {});
  });
  document
    .querySelector("#search-close")
    .addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) {
      const r = dialog.getBoundingClientRect();
      if (
        event.clientX < r.left ||
        event.clientX > r.right ||
        event.clientY < r.top ||
        event.clientY > r.bottom
      )
        dialog.close();
    }
  });
  input.addEventListener("input", search);
  dialog.addEventListener("keydown", (event) => {
    const links = [...results.querySelectorAll("a")];
    const current = links.indexOf(document.activeElement);
    if (event.key === "ArrowDown" && links.length) {
      event.preventDefault();
      links[(current + 1) % links.length].focus();
    }
    if (event.key === "ArrowUp" && links.length) {
      event.preventDefault();
      if (current <= 0) input.focus();
      else links[current - 1].focus();
    }
    if (
      event.key === "Enter" &&
      document.activeElement === input &&
      links.length
    )
      links[0].click();
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (dialog.open) dialog.close();
      else {
        dialog.showModal();
        input.focus();
        load().catch(() => {});
      }
    }
  });
})();
