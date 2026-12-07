// Общий JS сайта. Отклик кнопок на нажатие сделан на CSS, здесь — только то, без чего не обойтись.
// htmx подключается отдельно (vendor/htmx.min.js).

// ---------- Пароль: кнопка «показать» ----------
// Кнопки в разметке скрыты (hidden): без JS они были бы бесполезны.
function initPasswordToggles(root) {
  root.querySelectorAll("[data-toggle-password]").forEach((button) => {
    const input = document.getElementById(button.dataset.togglePassword);
    if (!input) return;
    button.hidden = false;
    button.addEventListener("click", () => {
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.textContent = show ? "Hide" : "Show";
      button.setAttribute("aria-pressed", String(show));
    });
  });
}

// ---------- Пароль: правила подсвечиваются по мере ввода ----------
// Те же проверки, что в app/auth/passwords.py::validate_password — менять только вместе.
const PASSWORD_CHECKS = {
  length: (p) => p.length >= 10,
  lower: (p) => /[a-z]/.test(p),
  upper: (p) => /[A-Z]/.test(p),
  digit: (p) => /[0-9]/.test(p),
  charset: (p) => /^[!-~]*$/.test(p),
};

function initPasswordRules(root) {
  root.querySelectorAll("[data-rules-for]").forEach((list) => {
    const input = document.getElementById(list.dataset.rulesFor);
    if (!input) return;
    const update = () => {
      const value = input.value;
      list.querySelectorAll("[data-rule]").forEach((item) => {
        const check = PASSWORD_CHECKS[item.dataset.rule];
        // пока поле пустое, ничего не подсвечиваем
        item.classList.toggle("is-ok", value !== "" && !!check && check(value));
      });
    };
    input.addEventListener("input", update);
    update();
  });
}

// Главное меню остаётся на странице, а HTMX обновляет содержимое и счётчики.
const tabNavigation = document.querySelector("[data-tab-navigation]");
if (tabNavigation) {
  const status = document.getElementById("tab-navigation-status");
  const scrollRestoreKey = "englishst:tab-scroll-restore";
  document.addEventListener("htmx:beforeHistoryUpdate", (event) => {
    if (event.detail.boosted && event.detail.history.type === "push") {
      history.replaceState({ ...history.state, tabScrollY: scrollY }, "");
    }
  });
  // При возврате HTMX перезагружает страницу и заменяет history.state.
  // Передаём новой странице только позицию прокрутки, без копии HTML.
  window.addEventListener("popstate", (event) => {
    if (!Number.isFinite(event.state?.tabScrollY)) return;
    try {
      sessionStorage.setItem(scrollRestoreKey, JSON.stringify({ url: location.href, top: event.state.tabScrollY }));
    } catch {
      // Если браузер отключил хранилище, остаётся штатная прокрутка.
    }
  }, true);
  window.addEventListener("pageshow", (event) => {
    try {
      const saved = JSON.parse(sessionStorage.getItem(scrollRestoreKey));
      sessionStorage.removeItem(scrollRestoreKey);
      if (!event.persisted && saved?.url === location.href) {
        history.replaceState({ ...history.state, tabScrollY: saved.top }, "");
        requestAnimationFrame(() => window.scrollTo(0, saved.top));
      }
    } catch {
      // Переход работает и без сохранённой позиции.
    }
  });
  tabNavigation.addEventListener("htmx:beforeRequest", (event) => {
    if (event.target.href === location.href) {
      event.preventDefault();
      return;
    }
    status.textContent = "";
  });
  for (const failure of ["htmx:responseError", "htmx:sendError", "htmx:timeout"]) {
    tabNavigation.addEventListener(failure, () => {
      status.textContent = "Couldn’t open this tab. Try again.";
    });
  }
  document.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.target?.id !== "main" || !event.detail.boosted) return;
    const currentVersion = document.querySelector('meta[name="app-static-v"]')?.content;
    const doc = new DOMParser().parseFromString(event.detail.serverResponse, "text/html");
    const nextVersion = doc.querySelector('meta[name="app-static-v"]')?.content;
    if (currentVersion && nextVersion && currentVersion !== nextVersion) {
      event.detail.shouldSwap = false;
      window.location.assign(event.detail.xhr.responseURL || window.location.href);
    }
  });
  document.addEventListener("htmx:afterSettle", (event) => {
    const main = event.target;
    if (main.id !== "main" || !event.detail.boosted) return;
    for (const link of tabNavigation.querySelectorAll(".tabbar-item")) {
      const active = link.pathname === location.pathname;
      link.classList.toggle("is-active", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    initPasswordToggles(main);
    initPasswordRules(main);
    initPetCarousels(main);
    initInlineEdit(main);
    initPushControls(main);
    initChatPushBanner(main);
    syncGarlandControls();
    main.focus({ preventScroll: true });
  });
}

// ---------- Подтверждение опасных действий ----------
let confirmationPending = false;
function confirmAction(message, { title = "Confirm action", label = "Continue", danger = false } = {}) {
  const dialog = document.getElementById("action-confirm");
  if (!dialog || confirmationPending || typeof dialog.showModal !== "function") return Promise.resolve(false);
  const trigger = document.activeElement;
  dialog.querySelector("#action-confirm-title").textContent = title;
  dialog.querySelector("#action-confirm-message").textContent = message;
  const button = dialog.querySelector("[data-confirm-button]");
  button.textContent = label;
  button.classList.toggle("btn-danger", danger);
  button.classList.toggle("btn-primary", !danger);
  dialog.showModal();
  confirmationPending = true;
  return new Promise((resolve) => {
    const listeners = new AbortController();
    const finish = (confirmed) => {
      listeners.abort();
      dialog.close();
      confirmationPending = false;
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
      resolve(confirmed);
    };
    dialog.querySelector("form").addEventListener("submit", (event) => {
      event.preventDefault();
      finish(event.submitter?.value === "confirm");
    }, { signal: listeners.signal });
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      finish(false);
    }, { signal: listeners.signal });
  });
}

// Повторяем отправку с исходной кнопкой после согласия, сохраняя обычное поведение формы.
const confirmedForms = new WeakSet();
document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.dataset.confirm || confirmedForms.has(form)) return;
  event.preventDefault();
  const submitter = event.submitter;
  if (!(await confirmAction(form.dataset.confirm)) || !form.isConnected) return;
  if (submitter && submitter.form !== form) return;
  confirmedForms.add(form);
  try {
    form.requestSubmit(submitter ?? undefined);
  } finally {
    confirmedForms.delete(form);
  }
}, true);

document.addEventListener("change", (event) => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.hasAttribute("data-avatar-upload") && input.files?.length) {
    input.form?.requestSubmit();
  }
});

// ---------- Защита от двойного нажатия ----------
// <form data-once>: после отправки кнопка блокируется, чтобы второй тап не создал дубль.
// Если страница вернулась из кэша «назад», кнопку возвращаем к жизни.
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || !(form instanceof HTMLFormElement) || form.dataset.once === undefined) return;
  // блокируем после того, как браузер соберёт данные формы
  setTimeout(() => form.querySelectorAll("[type=submit]:not(:disabled)").forEach((b) => {
    b.disabled = true;
    b.dataset.onceDisabled = "";
  }), 0);
});
// возвращаем только те кнопки, что заблокировали сами (выключенные сервером — например, «не хватает штампиков» — не трогаем)
window.addEventListener("pageshow", () => {
  document.querySelectorAll("form[data-once] [data-once-disabled]").forEach((b) => {
    b.disabled = false;
    delete b.dataset.onceDisabled;
  });
});

// ---------- Подсказка логина (форма нового ученика) ----------
// Поля имени и фамилии (data-login-suggest) через htmx просят логин, ответ — простой текст.
// hx-sync на форме отменяет устаревший запрос; #login не заменяется, а только получает value.
// Если учитель правил логин руками (data-manual), подсказку не применяем; очистил поле — подсказки снова работают.
function initLoginSuggest() {
  const login = document.getElementById("login");
  if (!login || !document.querySelector("[data-login-suggest]")) return;
  // логин, пришедший с сервера (форма с ошибками), считаем введённым вручную
  if (login.value !== "") login.dataset.manual = "1";
  login.addEventListener("input", () => {
    if (login.value === "") delete login.dataset.manual;
    else login.dataset.manual = "1";
  });
  document.addEventListener("htmx:afterRequest", (event) => {
    if (!event.target.matches("[data-login-suggest]") || !event.detail.successful) return;
    if (login.dataset.manual) return;
    login.value = event.detail.xhr.responseText;
  });
}

// ---------- Карусель питомцев в магазине ----------
function initPetCarousels(root) {
  root.querySelectorAll("[data-pet-carousel]").forEach((carousel) => {
    if (carousel.dataset.carouselReady) return;
    carousel.dataset.carouselReady = "1";
    const track = carousel.querySelector("[data-carousel-track]");
    const slides = [...carousel.querySelectorAll("[data-carousel-slide]")];
    if (!track || !slides.length) return;
    const prev = carousel.querySelector("[data-carousel-prev]");
    const next = carousel.querySelector("[data-carousel-next]");
    const dots = [...carousel.querySelectorAll("[data-carousel-dot]")];
    const counter = carousel.querySelector("[data-carousel-counter]");
    let index = 0;

    const show = (nextIndex) => {
      index = (nextIndex + slides.length) % slides.length;
      slides.forEach((slide, i) => {
        const active = i === index;
        slide.hidden = !active;
        slide.inert = !active;
      });
      dots.forEach((dot, i) => {
        const active = i === index;
        dot.classList.toggle("is-active", active);
        dot.setAttribute("aria-pressed", String(active));
      });
      if (counter) counter.textContent = `${index + 1} / ${slides.length}`;
    };

    prev?.addEventListener("click", () => show(index - 1));
    next?.addEventListener("click", () => show(index + 1));
    dots.forEach((dot) => {
      dot.addEventListener("click", () => show(Number(dot.dataset.carouselDot)));
    });
    show(0);
  });
}

// ---------- Инлайн-редактирование имени (карандашик) ----------
function initInlineEdit(root) {
  root.querySelectorAll("[data-inline-edit]").forEach((box) => {
    if (box.dataset.inlineEditReady) return;
    box.dataset.inlineEditReady = "1";
    const display = box.querySelector("[data-edit-display]");
    const form = box.querySelector("[data-edit-form]");
    const openBtn = box.querySelector("[data-edit-open]");
    const cancelBtn = box.querySelector("[data-edit-cancel]");
    if (!display || !form || !openBtn) return;

    const open = () => {
      display.hidden = true;
      form.hidden = false;
      form.querySelector("input:not([type=hidden])")?.focus();
    };
    const close = () => {
      form.hidden = true;
      display.hidden = false;
      openBtn.focus({ preventScroll: true });
    };

    openBtn.addEventListener("click", open);
    cancelBtn?.addEventListener("click", close);
    form.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });
  });
}

// ---------- Подсказка при покупке питомца с пустым именем ----------
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || !form.matches("[data-pet-buy-form]")) return;
  const input = form.querySelector('input[name="name"]');
  const err = form.querySelector("[data-pet-buy-error]");
  if (!input || input.disabled) return;
  if (input.value.trim() === "") {
    event.preventDefault();
    if (err) {
      err.textContent = "Choose a name for your pet";
      err.hidden = false;
    }
    input.setAttribute("aria-invalid", "true");
    input.focus();
  }
}, true);

document.addEventListener("input", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement)) return;
  const form = input.closest("[data-pet-buy-form]");
  if (!form || input.name !== "name") return;
  const err = form.querySelector("[data-pet-buy-error]");
  if (input.value.trim() !== "") {
    if (err) {
      err.hidden = true;
      err.textContent = "";
    }
    input.removeAttribute("aria-invalid");
  }
});

// На узком экране dev-переключатель по умолчанию свернут, чтобы не закрывать контент.
if (window.matchMedia("(max-width: 759px)").matches) {
  document.querySelectorAll("details.local-preview").forEach((d) => {
    d.open = false;
  });
}

// ---------- Всплывающие уведомления на открытом сайте ----------
function showToast({ title, body = "", url = "/", tag = "", urgent = false }) {
  const stack = document.getElementById("toast-stack");
  if (!stack) return;
  if (tag) {
    stack.querySelectorAll(`[data-toast-tag="${CSS.escape(tag)}"]`).forEach((old) => old.remove());
  }
  const card = document.createElement("div");
  card.className = urgent ? "toast-card is-urgent" : "toast-card";
  card.setAttribute("role", urgent ? "alert" : "status");
  if (tag) card.dataset.toastTag = tag;

  const link = document.createElement("a");
  link.className = "toast-link";
  link.href = typeof url === "string" && url.startsWith("/") ? url : "/";
  const strong = document.createElement("strong");
  strong.textContent = title || "English ST";
  link.append(strong);
  if (body) {
    const text = document.createElement("span");
    text.textContent = body;
    link.append(text);
  }

  const close = document.createElement("button");
  close.type = "button";
  close.className = "toast-close";
  close.setAttribute("aria-label", "Dismiss notification");
  close.textContent = "×";
  close.addEventListener("click", () => card.remove());

  card.append(link, close);
  stack.append(card);

  const lifetime = urgent ? 10000 : 7000;
  let timer = setTimeout(() => card.remove(), lifetime);
  card.addEventListener("mouseenter", () => clearTimeout(timer));
  card.addEventListener("mouseleave", () => {
    clearTimeout(timer);
    timer = setTimeout(() => card.remove(), 3500);
  });
}

function bumpChatUnread() {
  const slot = document.getElementById("chat-nav-count");
  if (!slot) return;
  let badge = slot.querySelector("[data-chat-unread]");
  const current = badge ? Number(badge.dataset.count || badge.textContent.replace("+", "")) || 0 : 0;
  const next = current + 1;
  if (!badge) {
    badge = document.createElement("span");
    badge.className = "tabbar-badge";
    badge.dataset.chatUnread = "";
    slot.append(badge);
  }
  badge.dataset.count = String(next);
  badge.textContent = next < 100 ? String(next) : "99+";
  badge.setAttribute("aria-label", `Unread: ${next}`);
}

function showMessageToast(msg) {
  const m = msg?.message;
  if (!m) return;
  const body = { image: "Photo", sticker: "Sticker" }[m.kind] ?? m.text ?? "";
  const isGroup = msg.room?.kind === "group";
  const authorFirst = (m.author?.name || "").split(" ")[0] || "Message";
  const title = isGroup ? (msg.room.title || "Group chat") : (m.author?.name || "New message");
  const text = isGroup ? `${authorFirst}: ${body}` : body;
  showToast({ title, body: text, url: `/chat/${m.room_id}`, tag: `room-${m.room_id}` });
}

window.estNotify = showToast;
window.estBumpChatUnread = bumpChatUnread;
window.estShowMessageToast = showMessageToast;

// ---------- Глобальный WebSocket вне комнаты чата ----------
function initLiveNotifications() {
  if (!document.getElementById("toast-stack") || document.getElementById("chat-data")) return;
  let socket = null;
  let retry = 0;

  const sendPresence = () => {
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "presence", visible: document.visibilityState === "visible" }));
    }
  };

  const connect = () => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(`${proto}://${location.host}/ws/chat`);
    socket.addEventListener("open", () => {
      retry = 0;
      sendPresence();
    });
    socket.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      if (msg.type === "message" && msg.notify) {
        showMessageToast(msg);
        bumpChatUnread();
      } else if (msg.type === "pet_reminder") {
        showToast({
          title: msg.title,
          body: msg.body,
          url: msg.url || "/pets",
          tag: msg.tag || "pets",
          urgent: !!msg.urgent,
        });
      }
    });
    socket.addEventListener("close", (event) => {
      if (event.code === 1008) return; // сессия завершена
      const delay = Math.min(30000, 1000 * 2 ** retry) * (0.75 + Math.random() / 2);
      retry += 1;
      setTimeout(connect, delay);
    });
  };

  document.addEventListener("visibilitychange", sendPresence);
  connect();
}

// ---------- Web Push: общие функции и настройки в профиле ----------
function base64UrlToUint8Array(value) {
  const pad = "=".repeat((4 - (value.length % 4)) % 4);
  const raw = atob((value + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (ch) => ch.charCodeAt(0));
}

function pushBrowserBlockReason() {
  const isIos = /iphone|ipad|ipod/i.test(navigator.userAgent);
  const isStandalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  if (isIos && !isStandalone) {
    return "On iPhone and iPad, tap Share → Add to Home Screen first to enable background notifications.";
  }
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
    return "This browser doesn’t support background push notifications. In-app alerts still work.";
  }
  return "";
}

async function syncPushSubscription(sub) {
  const json = sub.toJSON();
  const resp = await fetch("/notifications/subscribe", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ endpoint: json.endpoint, keys: json.keys }),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({}));
    throw new Error(data.error || "Could not save notification subscription.");
  }
}

async function enablePushOnDevice(vapidKey) {
  const permission = await Notification.requestPermission();
  if (permission !== "granted") {
    return {
      ok: false,
      denied: permission === "denied",
      message: permission === "denied"
        ? "Notifications are blocked in your browser settings."
        : "Permission was dismissed. Try again whenever you’re ready.",
    };
  }
  const reg = await navigator.serviceWorker.ready;
  const sub = await reg.pushManager.subscribe({
    userVisibleOnly: true,
    applicationServerKey: base64UrlToUint8Array(vapidKey),
  });
  await syncPushSubscription(sub);
  return { ok: true, denied: false, message: "Background notifications are on for this device." };
}

function initPushControls(root) {
  root.querySelectorAll("[data-push-box]").forEach((box) => {
    if (box.dataset.pushReady) return;
    box.dataset.pushReady = "1";
    const status = box.querySelector("[data-push-status]");
    const toggle = box.querySelector("[data-push-toggle]");
    const testBtn = box.querySelector("[data-push-test]");
    const vapidKey = box.dataset.vapidKey || "";
    if (!status || !toggle) return;

    const blockedReason = pushBrowserBlockReason();
    if (blockedReason) {
      status.textContent = blockedReason;
      toggle.disabled = true;
      return;
    }

    const setSubscribed = (active, message) => {
      toggle.dataset.subscribed = active ? "1" : "";
      toggle.textContent = active ? "Disable on this device" : "Enable on this device";
      toggle.classList.toggle("btn-secondary", active);
      toggle.classList.toggle("btn-primary", !active);
      toggle.disabled = false;
      if (testBtn) testBtn.hidden = !active;
      if (message) status.textContent = message;
    };

    const refresh = async () => {
      if (Notification.permission === "denied") {
        setSubscribed(false, "Notifications are blocked in your browser settings.");
        toggle.disabled = true;
        return;
      }
      try {
        const reg = await navigator.serviceWorker.ready;
        const sub = await reg.pushManager.getSubscription();
        if (sub) {
          await syncPushSubscription(sub);
          setSubscribed(true, "Background notifications are on for this device.");
        } else {
          setSubscribed(false, "Turn on notifications to get alerts even when the tab is closed.");
        }
      } catch (err) {
        setSubscribed(false, err.message || "Could not check notification status.");
      }
    };

    toggle.addEventListener("click", async () => {
      toggle.disabled = true;
      try {
        const reg = await navigator.serviceWorker.ready;
        const existing = await reg.pushManager.getSubscription();
        if (existing) {
          const endpoint = existing.endpoint;
          await existing.unsubscribe();
          await fetch("/notifications/unsubscribe", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ endpoint }),
          });
          setSubscribed(false, "Notifications turned off on this device.");
          return;
        }
        const result = await enablePushOnDevice(vapidKey);
        setSubscribed(result.ok, result.message);
        if (result.denied) toggle.disabled = true;
      } catch (err) {
        setSubscribed(false, err.message || "Could not enable notifications on this device.");
      }
    });

    testBtn?.addEventListener("click", async () => {
      testBtn.disabled = true;
      try {
        const resp = await fetch("/notifications/test", { method: "POST" });
        const data = await resp.json().catch(() => ({}));
        status.textContent = resp.ok
          ? "Test notification sent. Check your browser alerts."
          : (data.error || "Could not send a test notification.");
      } catch {
        status.textContent = "Could not send a test notification.";
      } finally {
        testBtn.disabled = false;
      }
    });

    refresh();
  });
}

// ---------- Плашка включения уведомлений во вкладке чатов ----------
function initChatPushBanner(root) {
  root.querySelectorAll("[data-chat-push-banner]").forEach((banner) => {
    if (banner.dataset.bannerReady === "1") return;
    banner.dataset.bannerReady = "1";
    const vapidKey = banner.dataset.vapidKey || "";
    const textEl = banner.querySelector("[data-banner-text]");
    const enableBtn = banner.querySelector("[data-banner-enable]");
    const dismissBtn = banner.querySelector("[data-banner-dismiss]");
    const actionsEl = banner.querySelector(".chat-push-banner-actions");
    if (!vapidKey || !enableBtn || !dismissBtn) return;
    if (pushBrowserBlockReason() || Notification.permission === "denied") return;

    const DISMISS_KEY = "englishst:push-prompt-dismissed";
    const DISMISS_MS = 7 * 24 * 60 * 60 * 1000;
    try {
      const dismissedAt = Number(localStorage.getItem(DISMISS_KEY) || "0");
      if (dismissedAt && Date.now() - dismissedAt < DISMISS_MS) return;
    } catch {
      // Без localStorage всё равно покажем плашку
    }

    const rememberDismiss = () => {
      try {
        localStorage.setItem(DISMISS_KEY, String(Date.now()));
      } catch {}
    };

    dismissBtn.addEventListener("click", () => {
      rememberDismiss();
      banner.hidden = true;
    });

    enableBtn.addEventListener("click", async () => {
      enableBtn.disabled = true;
      dismissBtn.disabled = true;
      try {
        const result = await enablePushOnDevice(vapidKey);
        if (result.ok) {
          if (textEl) textEl.textContent = "Notifications are on for this device!";
          if (actionsEl) actionsEl.hidden = true;
          setTimeout(() => { banner.hidden = true; }, 2500);
        } else {
          if (textEl) textEl.textContent = result.message;
          enableBtn.disabled = result.denied;
          dismissBtn.disabled = false;
          if (result.denied) rememberDismiss();
        }
      } catch (err) {
        if (textEl) textEl.textContent = err.message || "Could not enable notifications on this device.";
        enableBtn.disabled = false;
        dismissBtn.disabled = false;
      }
    });

    navigator.serviceWorker.ready.then(async (reg) => {
      const existing = await reg.pushManager.getSubscription();
      if (!existing && banner.isConnected) {
        banner.hidden = false;
      }
    }).catch(() => {});
  });
}

// ---------- Праздничная гирлянда ----------
const GARLAND_KEY = "englishst:garland";

function isGarlandOn() {
  return !document.documentElement.classList.contains("garland-off");
}

function syncGarlandControls() {
  const on = isGarlandOn();
  document.querySelectorAll("[data-garland-checkbox]").forEach((input) => {
    input.checked = on;
  });
  document.querySelectorAll("[data-garland-toggle]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(on));
    const label = btn.querySelector("[data-garland-label]");
    if (label) label.textContent = on ? "Holiday lights: On" : "Holiday lights: Off";
  });
}

function setGarland(enabled) {
  document.documentElement.classList.toggle("garland-off", !enabled);
  try {
    localStorage.setItem(GARLAND_KEY, enabled ? "on" : "off");
  } catch {}
  syncGarlandControls();
}

document.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  if (target.closest("[data-garland-off]")) {
    setGarland(false);
  } else if (target.closest("[data-garland-toggle]")) {
    setGarland(!isGarlandOn());
  }
});

document.addEventListener("change", (event) => {
  const input = event.target;
  if (input instanceof HTMLInputElement && input.hasAttribute("data-garland-checkbox")) {
    setGarland(input.checked);
  }
});

// ---------- PWA: service worker кэширует только статику (см. static/js/sw.js) ----------
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {}); // без него сайт работает так же
  });
}

initPasswordToggles(document);
initPasswordRules(document);
initLoginSuggest();
initPetCarousels(document);
initInlineEdit(document);
initPushControls(document);
initChatPushBanner(document);
syncGarlandControls();
initLiveNotifications();
