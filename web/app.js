(() => {
  "use strict";

  const API = "";                       // same-origin; поменяй на http://localhost:8000 при отдельном фронте
  const SESSION_KEY = "neoflex.session_id";

  const chatEl   = document.getElementById("chat");
  const formEl   = document.getElementById("composer");
  const inputEl  = document.getElementById("input");
  const sendEl   = document.getElementById("send");
  const newBtn   = document.getElementById("new-session");
  const sessLbl  = document.getElementById("session-label");

  let busy = false;

  function newSessionId() {
    // session_id: 1–128 символов из букв, цифр, _ . : -
    const id = (crypto.randomUUID && crypto.randomUUID()) ||
               ("s_" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8));
    return String(id).replace(/[^A-Za-z0-9_.:-]/g, "").slice(0, 128) || "s_default";
  }
  function getSessionId() {
    let id = localStorage.getItem(SESSION_KEY);
    if (!id) { id = newSessionId(); localStorage.setItem(SESSION_KEY, id); }
    return id;
  }
  function resetSession() {
    const id = newSessionId();
    localStorage.setItem(SESSION_KEY, id);
    renderSession();
    chatEl.innerHTML = "";
    addSystem("Новая сессия. История диалога начата заново.");
  }
  function renderSession() {
    const id = getSessionId();
    sessLbl.textContent = "session: " + id;
  }

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function addUser(text) {
    const wrap = el("div", "msg user");
    wrap.appendChild(el("div", "bubble", text));
    chatEl.appendChild(wrap);
    scrollDown();
    return wrap;
  }
  function addBotShell() {
    const wrap = el("div", "msg bot");
    const bubble = el("div", "bubble typing");
    bubble.dataset.role = "answer";
    wrap.appendChild(bubble);
    chatEl.appendChild(wrap);
    scrollDown();
    return { wrap, bubble };
  }
  function addSystem(text) {
    const wrap = el("div", "msg bot");
    const bubble = el("div", "bubble", text);
    bubble.style.opacity = ".7";
    wrap.appendChild(bubble);
    chatEl.appendChild(wrap);
    scrollDown();
  }
  function renderSources(container, sources) {
    if (!Array.isArray(sources) || sources.length === 0) return;
    const prev = container.querySelector(".sources");
    if (prev) prev.remove();

    const box = el("div", "sources");
    box.appendChild(el("div", "sources-title", "Источники"));
    const ul = el("ul");
    for (const s of sources) {
      const li = el("li");
      const a = el("a", null, s.source || "источник");
      a.href = s.source || "#";
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      li.appendChild(a);
      if (s.snippet) li.appendChild(el("div", "snippet", s.snippet));
      ul.appendChild(li);
    }
    box.appendChild(ul);
    container.appendChild(box);
    scrollDown();
  }
  function scrollDown() {
    chatEl.scrollTop = chatEl.scrollHeight;
  }

  async function consumeSSE(response, onEvent) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      let sep;
      while ((sep = buffer.indexOf("\n\n")) !== -1 ||
             (sep = buffer.indexOf("\r\n\r\n")) !== -1) {
        const raw = buffer.slice(0, sep);
        buffer = buffer.slice(sep + (buffer[sep] === "\r" ? 4 : 2));
        const dataLines = raw.split(/\r?\n/).filter(l => l.startsWith("data:"));
        for (const line of dataLines) {
          const payload = line.slice(5).trim();
          if (!payload) continue;
          try {
            onEvent(JSON.parse(payload));
          } catch (e) {
            console.warn("Не удалось распарсить SSE:", payload, e);
          }
        }
      }
    }
    const rest = buffer.trim();
    if (rest.startsWith("data:")) {
      try { onEvent(JSON.parse(rest.slice(5).trim())); } catch {}
    }
  }

    async function send(question) {
    if (busy) return;
    busy = true;
    sendEl.disabled = true;

    addUser(question);
    const { wrap, bubble } = addBotShell();

    const sessionId = getSessionId();
    const isStream = document.getElementById("stream-toggle").checked;

    // Выбираем эндпоинт в зависимости от галочки
    const endpoint = isStream ? "/chat/stream" : "/chat";
    const body = { session_id: sessionId, question };

    try {
      const resp = await fetch(API + endpoint, {
        method: "POST",
        headers: {
            "Content-Type": "application/json",
            "Accept": isStream ? "text/event-stream" : "application/json"
        },
        body: JSON.stringify(body),
      });

      if (!resp.ok) {
        let detail = "HTTP " + resp.status;
        try { const j = await resp.json(); detail = j.detail || detail; } catch {}
        throw new Error(detail);
      }

      if (isStream) {
        // --- ЛОГИКА СТРИМИНГА ---
        let answer = "";
        let gotSources = false;

        await consumeSSE(resp, (ev) => {
          if (!ev || typeof ev !== "object") return;
          switch (ev.type) {
            case "token":
              answer += ev.data || "";
              bubble.textContent = answer;
              bubble.classList.add("typing");
              scrollDown();
              break;
            case "sources":
              gotSources = true;
              renderSources(wrap, ev.data);
              break;
            case "error":
              bubble.classList.remove("typing");
              bubble.classList.add("error");
              bubble.textContent = answer
                ? answer + "\n\n[Ошибка: " + (ev.data || "неизвестно") + "]"
                : "Ошибка: " + (ev.data || "неизвестно");
              break;
            case "done":
              bubble.classList.remove("typing");
              if (!answer && !gotSources) bubble.textContent = "(пустой ответ)";
              break;
          }
        });

        bubble.classList.remove("typing");
        if (!answer && !gotSources) bubble.textContent = "(пустой ответ)";

      } else {
        // --- ЛОГИКА ОБЫЧНОГО ОТВЕТА (JSON) ---
        const data = await resp.json();
        bubble.classList.remove("typing");
        bubble.textContent = data.answer || "(пустой ответ)";

        if (data.source_documents && data.source_documents.length > 0) {
          renderSources(wrap, data.source_documents);
        }
      }
    } catch (err) {
      bubble.classList.remove("typing");
      bubble.classList.add("error");
      bubble.textContent = "Не удалось получить ответ: " + (err.message || err);
    } finally {
      busy = false;
      sendEl.disabled = false;
      inputEl.focus();
    }
  }

  formEl.addEventListener("submit", (e) => {
    e.preventDefault();
    const q = inputEl.value.trim();
    if (!q || busy) return;
    inputEl.value = "";
    autoGrow();
    send(q);
  });

  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      formEl.requestSubmit();
    }
  });

  function autoGrow() {
    inputEl.style.height = "auto";
    inputEl.style.height = Math.min(inputEl.scrollHeight, 200) + "px";
  }
  inputEl.addEventListener("input", autoGrow);

  newBtn.addEventListener("click", () => {
    if (busy) return;
    resetSession();
  });

  // ---------- init ----------
  renderSession();
  addSystem(
    "Здравствуйте! Я ассистент Neoflex. Спросите о компании, её услугах и проектах — " +
    "или просто побеседуйте. Для вопросов об актуальных событиях я могу сходить в веб-поиск."
  );
  inputEl.focus();
})();