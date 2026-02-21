(() => {
  "use strict";

  // Mini helpers
  const $ = (id) => document.getElementById(id);

  async function jget(url) {
    const r = await fetch(url, { headers: { Accept: "application/json" } });
    if (!r.ok) throw new Error(await r.text());
    return await r.json();
  }

  async function jpost(url, bodyObj) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(bodyObj ?? {}),
    });
    if (!r.ok) throw new Error(await r.text());
    return await r.json();
  }

  async function uploadPst(file) {
    const fd = new FormData();
    fd.append("file", file, file.name);

    const r = await fetch("/api/psts", { method: "POST", body: fd });
    if (!r.ok) throw new Error(await r.text());
    return await r.json(); // { id: "..." } (ou { pst_id: "..." } selon backend)
  }

  // ------- Global Ollama pill (INDEX page only) -------
  async function refreshOllamaPillOnly() {
    const pill = $("ollamaPill");
    if (!pill) return;

    try {
      const r = await fetch("/api/ai/status", { headers: { Accept: "application/json" } });
      if (!r.ok) throw new Error(`HTTP ${r.status}: ${await r.text()}`);
      const s = await r.json();

      const reachable = s.reachable === true;
      const busy = (s.in_flight || 0) > 0;

      pill.classList.remove("ok", "warn");
      pill.classList.add(reachable ? "ok" : "warn");
      pill.textContent = reachable ? (busy ? "Ollama BUSY" : "Ollama OK") : "Ollama OFF";
    } catch (e) {
      console.error("Ollama pill refresh failed:", e);
      pill.classList.remove("ok");
      pill.classList.add("warn");
      pill.textContent = "Ollama OFF";
    }
  }

  function bootGlobalAiPill() {
    const boot = window.PST_VIEWER_BOOT || {};
    if (boot.page === "pst") return; // sur page PST, c'est gere par bootPst()
    refreshOllamaPillOnly().catch(() => {});
    setInterval(() => refreshOllamaPillOnly().catch(() => {}), 2000);
  }

  // -------- INDEX PAGE --------
  function bootIndex() {
    const uploadForm = $("uploadForm");
    const pstFile = $("pstFile");
    const uploadStatus = $("uploadStatus");
    const pstList = $("pstList");

    if (!uploadForm || !pstFile || !uploadStatus || !pstList) return;

    function setStatus(txt, kind = "") {
      uploadStatus.textContent = txt || "";
      uploadStatus.className = kind ? `status ${kind}` : "status";
    }

    function renderPsts(psts) {
      pstList.innerHTML = "";

      if (!psts || psts.length === 0) {
        const empty = document.createElement("div");
        empty.className = "muted";
        empty.textContent = "Aucun PST charge.";
        pstList.appendChild(empty);
        return;
      }

      for (const p of psts) {
        const item = document.createElement("div");
        item.className = "pstitem";

        const left = document.createElement("div");
        left.className = "pstitem__left";

        const title = document.createElement("div");
        title.className = "pstitem__title";
        title.textContent = p.filename || p.id;

        const meta = document.createElement("div");
        meta.className = "pstitem__meta muted small";
        meta.textContent =
          `Status: ${p.status} - Messages: ${p.message_count ?? 0}` +
          (p.last_progress ? ` - ${p.last_progress}` : "");

        left.appendChild(title);
        left.appendChild(meta);

        if (p.error) {
          const err = document.createElement("div");
          err.className = "small";
          err.style.color = "var(--warn)";
          err.textContent = `Erreur: ${p.error}`;
          left.appendChild(err);
        }

        const actions = document.createElement("div");
        actions.className = "pstitem__actions";

        const openBtn = document.createElement("button");
        openBtn.textContent = "Ouvrir";
        openBtn.addEventListener("click", () => {
          window.location.href = `/pst/${p.id}`;
        });

        const reindex = document.createElement("button");
        reindex.className = "secondary";
        reindex.textContent = "Reindexer";
        reindex.addEventListener("click", async () => {
          try {
            setStatus("Reindexation lancee...", "info");
            await jpost(`/api/psts/${p.id}/reindex`, {});
            const psts2 = await loadPsts();
            if (shouldPoll(psts2)) startPolling();
            setStatus("Reindexation demandee.", "ok");
          } catch (e) {
            setStatus(`Erreur reindexation: ${e.message}`, "err");
          }
        });

        actions.appendChild(openBtn);
        actions.appendChild(reindex);

        item.appendChild(left);
        item.appendChild(actions);
        pstList.appendChild(item);
      }
    }

    async function loadPsts() {
      const res = await jget("/api/psts");
      const psts = Array.isArray(res) ? res : (res.psts || []);
      renderPsts(psts);
      return psts;
    }

    // Poll only when at least one PST is INDEXING
    let pollTimer = null;

    function shouldPoll(psts) {
      return (psts || []).some((p) => p.status === "INDEXING");
    }

    function startPolling() {
      if (pollTimer) return;
      pollTimer = setInterval(async () => {
        try {
          const psts = await loadPsts();
          if (!shouldPoll(psts)) stopPolling();
        } catch {
          // ignore transient
        }
      }, 5000);
    }

    function stopPolling() {
      if (!pollTimer) return;
      clearInterval(pollTimer);
      pollTimer = null;
    }

    uploadForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        const file = pstFile.files && pstFile.files[0];
        if (!file) {
          setStatus("Selectionne un fichier PST.", "err");
          return;
        }

        setStatus("Upload en cours...", "info");
        const up = await uploadPst(file);
        const id = up.id || up.pst_id;
        if (!id) throw new Error("Reponse upload invalide (id manquant).");

        // Demarre explicitement l'indexation (idempotent si deja lance cote serveur)
        setStatus(`Upload OK. Demarrage indexation... (id=${id})`, "info");
        await jpost(`/api/psts/${id}/reindex`, {});

        setStatus(`Upload OK. Indexation lancee (id=${id}).`, "ok");

        const psts = await loadPsts();
        if (shouldPoll(psts)) startPolling();
      } catch (e2) {
        setStatus(`Erreur upload: ${e2.message}`, "err");
      }
    });

    // initial load
    loadPsts()
      .then((psts) => {
        if (shouldPoll(psts)) startPolling();
      })
      .catch((e) => setStatus(`Erreur chargement PST: ${e.message}`, "err"));
  }

  // -------- PST PAGE --------
  function bootPst() {
    const boot = window.PST_VIEWER_BOOT || {};
    if (boot.page !== "pst") return;

    const pstId = boot.pst_id;
    if (!pstId) return;

    // Search controls
    const q = $("q");
    const sender = $("sender");
    const to_ = $("to_");
    const subject = $("subject");
    const folder = $("folder");
    const includeBody = $("includeBody");
    const engine = $("engine");
    const embedBtn = $("embedBtn");
    const mode = $("mode");
    const ollamaPill = $("ollamaPill");
    const aiTestBtn = $("aiTestBtn");
    const searchBtn = $("searchBtn");

    // List & pager
    const msgList = $("msgList");
    const count = $("count");
    const prevBtn = $("prevBtn");
    const nextBtn = $("nextBtn");
    const pageLbl = $("pageLbl");

    // Detail panel
    const dSubject = $("dSubject");
    const dFrom = $("dFrom");
    const dTo = $("dTo");
    const dCc = $("dCc");
    const dDate = $("dDate");
    const dFolder = $("dFolder");
    const dBody = $("dBody");
    const dAttachments = $("dAttachments");

    const reindexBtn = $("reindexBtn");
    const aiStatus = $("aiStatus");
    const embedProgressBox = $("embedProgressBox");
    const embedProgressText = $("embedProgressText");
    const embedProgressBar = $("embedProgressBar");
    const embedPartialWarn = $("embedPartialWarn");

    if (!msgList || !dBody) return;

    let limit = 50;
    let offset = 0;
    let total = 0;
    let lastEngineUsed = "lexical";
    let lastNote = null;
    let lastOllamaMs = null;
    let currentMsgId = null;
    let lastEmbedStatus = { total: 0, done: 0, running: false };

    function setPager() {
      const page = total ? Math.floor(offset / limit) + 1 : 0;
      const pages = total ? Math.ceil(total / limit) : 0;

      if (pageLbl) pageLbl.textContent = pages ? `${page}/${pages}` : "";
      const extra = lastEngineUsed ? ` - ${lastEngineUsed}` : "";
      const ms = lastOllamaMs != null ? ` - ${lastOllamaMs}ms` : "";
      const note = lastNote ? ` - ${lastNote}` : "";
      if (count) count.textContent = total ? `${total} message(s)${extra}${ms}${note}` : "0 message";

      if (prevBtn) prevBtn.disabled = offset <= 0;
      if (nextBtn) nextBtn.disabled = offset + limit >= total;
    }

    function updateEmbedProgress(s) {
      const total = Number(s?.total_messages ?? s?.total ?? 0);
      const done = Number(s?.embedded_messages ?? s?.done ?? 0);
      const running = !!s?.running;
      lastEmbedStatus = { total, done, running };

      if (!embedProgressBox) return;

      const show = running || total > 0;
      embedProgressBox.classList.toggle("hidden", !show);
      if (!show) return;

      const pct = total > 0 ? Math.max(0, Math.min(100, Math.round((done / total) * 100))) : 0;
      if (embedProgressBar) embedProgressBar.style.width = `${pct}%`;
      if (embedProgressText) {
        const state = running ? "en cours..." : "pret";
        embedProgressText.textContent = `${done}/${total} (${pct}%) - ${state}`;
      }
      embedProgressBox.classList.toggle("is-running", running);

      const sem = ((engine && engine.value) || "lexical") === "semantic";
      const partial = sem && total > 0 && done < total;
      if (embedPartialWarn) embedPartialWarn.classList.toggle("hidden", !partial);
    }

    function buildParams() {
      const params = new URLSearchParams();
      params.set("limit", String(limit));
      params.set("offset", String(offset));

      const qv = ((q && q.value) || "").trim();
      const sv = ((sender && sender.value) || "").trim();
      const tv = ((to_ && to_.value) || "").trim();
      const subjv = ((subject && subject.value) || "").trim();
      const foldv = ((folder && folder.value) || "").trim();

      if (qv) params.set("q", qv);
      if (sv) params.set("sender", sv);
      if (tv) params.set("to_", tv);
      if (subjv) params.set("subject", subjv);
      if (foldv) params.set("folder", foldv);

      const modev = ((mode && mode.value) || "all").trim();
      if (modev) params.set("mode", modev);

      const include = includeBody && includeBody.checked ? "1" : "0";
      params.set("include_body", include);

      const eng = ((engine && engine.value) || "lexical").trim();
      if (eng) params.set("engine", eng);

      return params;
    }

    function renderList(items) {
      msgList.innerHTML = "";
      for (const it of items || []) {
        const row = document.createElement("div");
        row.className = "msg";
        row.dataset.msgid = String(it.id);

        const subj = document.createElement("div");
        subj.className = "msg__subject";
        subj.textContent = it.subject || "(sans objet)";

        const meta = document.createElement("div");
        meta.className = "msg__meta";
        const date = it.date || it.sent_at || it.received_at || "";
        const from = it.sender || "";
        const fold = it.folder || "";
        const score = typeof it.score === "number" ? ` - score ${it.score.toFixed(3)}` : "";
        meta.textContent = `${date} - ${from}` + (fold ? ` - ${fold}` : "") + score;

        const snip = document.createElement("div");
        snip.className = "msg__snippet";
        snip.textContent = it.snippet || "";

        row.appendChild(subj);
        row.appendChild(meta);
        if (it.snippet) row.appendChild(snip);

        row.addEventListener("click", () => openMessage(it.id));
        msgList.appendChild(row);
      }
    }

    async function loadMessages() {
      const params = buildParams();
      const res = await jget(`/api/psts/${pstId}/messages?` + params.toString());
      total = res.total ?? 0;
      lastEngineUsed = res.engine_used || "lexical";
      lastNote = res.note || null;
      lastOllamaMs = res.ollama_ms != null ? res.ollama_ms : null;
      renderList(res.items || []);
      setPager();

      if (currentMsgId != null) {
        const stillThere = (res.items || []).some((x) => x.id === currentMsgId);
        if (!stillThere) currentMsgId = null;
      }
    }

    function setDetailEmpty() {
      if (dSubject) dSubject.textContent = "Selectionne un email...";
      if (dFrom) dFrom.textContent = "";
      if (dTo) dTo.textContent = "";
      if (dCc) dCc.textContent = "";
      if (dDate) dDate.textContent = "";
      if (dFolder) dFolder.textContent = "";
      if (dBody) dBody.textContent = "";
      if (dAttachments) dAttachments.innerHTML = "";
    }

    async function loadAttachments(msgId) {
      if (!dAttachments) return;
      dAttachments.innerHTML = "";

      try {
        const atts = await jget(`/api/psts/${pstId}/messages/${msgId}/attachments`);
        if (!atts || atts.length === 0) {
          dAttachments.textContent = "-";
          return;
        }

        const wrap = document.createElement("span");
        for (const a of atts) {
          const link = document.createElement("a");
          link.href = a.url;
          link.target = "_blank";
          link.rel = "noopener";
          link.textContent = a.filename || `attachment_${a.id}`;
          link.className = "link";
          wrap.appendChild(link);

          const sep = document.createElement("span");
          sep.textContent = "  ";
          wrap.appendChild(sep);
        }
        dAttachments.appendChild(wrap);
      } catch {
        dAttachments.textContent = "-";
      }
    }

    async function openMessage(msgId) {
      try {
        currentMsgId = msgId;
        const m = await jget(`/api/psts/${pstId}/messages/${msgId}`);

        if (dSubject) dSubject.textContent = m.subject || "(sans objet)";
        if (dFrom) dFrom.textContent = m.sender || "";
        if (dTo) dTo.textContent = m.to || m.to_ || "";
        if (dCc) dCc.textContent = m.cc || "";
        if (dDate) dDate.textContent = m.date || m.sent_at || m.received_at || "";
        if (dFolder) dFolder.textContent = m.folder || "";
        if (dBody) dBody.textContent = m.body || "";

        await loadAttachments(msgId);
      } catch (e) {
        if (aiStatus) aiStatus.textContent = `Erreur ouverture message: ${e.message}`;
      }
    }

    // Events
    if (engine) {
      engine.addEventListener("change", () => {
        updateEmbedProgress(lastEmbedStatus);
      });
    }

    if (searchBtn) {
      searchBtn.addEventListener("click", async () => {
        offset = 0;
        setDetailEmpty();
        await loadMessages();
      });
    }

    const enterHandler = async (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        offset = 0;
        setDetailEmpty();
        await loadMessages();
      }
    };
    if (q) q.addEventListener("keydown", enterHandler);

    if (prevBtn) {
      prevBtn.addEventListener("click", async () => {
        offset = Math.max(0, offset - limit);
        await loadMessages();
      });
    }
    if (nextBtn) {
      nextBtn.addEventListener("click", async () => {
        offset = Math.min(Math.max(0, total - 1), offset + limit);
        await loadMessages();
      });
    }

    if (reindexBtn) {
      reindexBtn.addEventListener("click", async () => {
        reindexBtn.disabled = true;
        try {
          if (aiStatus) aiStatus.textContent = "Reindexation lancee...";
          await jpost(`/api/psts/${pstId}/reindex`, {});
          offset = 0;
          setDetailEmpty();
          await loadMessages();
          if (aiStatus) aiStatus.textContent = "Reindexation demandee.";
        } catch (e) {
          if (aiStatus) aiStatus.textContent = `Erreur reindexation: ${e.message}`;
        } finally {
          reindexBtn.disabled = false;
        }
      });
    }

    async function refreshStatus() {
      try {
        const s = await jget("/api/ai/status");
        const reachable = s.reachable === true;
        const busy = (s.in_flight || 0) > 0;

        if (ollamaPill) {
          ollamaPill.classList.remove("ok", "warn");
          ollamaPill.classList.add(reachable ? "ok" : "warn");
          ollamaPill.textContent = reachable ? (busy ? "Ollama BUSY" : "Ollama OK") : "Ollama OFF";
        }

        let parts = [];
        parts.push(`Ollama: ${reachable ? "OK" : "OFF"}`);
        if (busy) parts.push("busy");
        if (s.chat_model) parts.push(`chat=${s.chat_model}`);
        if (s.embed_model) parts.push(`embed=${s.embed_model}`);
        if (s.models_count != null) parts.push(`models=${s.models_count}`);
        if (s.models_dir) parts.push(`dir=${s.models_dir}`);
        if (s.last_call && s.last_call.kind) parts.push(`last=${s.last_call.kind}:${s.last_call.ms}ms`);
        if (s.last_ok_at) parts.push(`ok_at=${s.last_ok_at}`);
        if (s.last_error) parts.push(`err=${s.last_error}`);

        try {
          const e = await jget(`/api/psts/${pstId}/embeddings/status`);
          const totalEmb = e?.total_messages ?? e?.total;
          const doneEmb = e?.embedded_messages ?? e?.done;
          if (totalEmb != null && doneEmb != null) {
            const run = e.running ? " (building...)" : "";
            parts.push(`embeddings=${doneEmb}/${totalEmb}${run}`);
          }
          updateEmbedProgress(e);
        } catch (_) {}

        if (aiStatus) aiStatus.textContent = parts.join(" - ");
      } catch (_) {
        if (ollamaPill) {
          ollamaPill.classList.remove("ok");
          ollamaPill.classList.add("warn");
          ollamaPill.textContent = "Ollama OFF";
        }
      }
    }

    if (embedBtn) {
      embedBtn.addEventListener("click", async () => {
        try {
          embedBtn.disabled = true;
          embedBtn.textContent = "Index IA...";
          const inc = includeBody && includeBody.checked ? 1 : 0;
          await jpost(`/api/psts/${pstId}/embeddings/rebuild?include_body=${inc}`, {});
          await refreshStatus();
        } catch (e) {
          if (aiStatus) aiStatus.textContent = `Erreur index IA: ${e.message}`;
        } finally {
          embedBtn.disabled = false;
          embedBtn.textContent = "Indexer IA";
        }
      });
    }

    if (aiTestBtn) {
      aiTestBtn.addEventListener("click", async () => {
        try {
          aiTestBtn.disabled = true;
          const r = await jpost("/api/ai/selftest", {});
          if (aiStatus) {
            if (r.ok) {
              aiStatus.textContent = `Selftest OK - ${r.kind} - ${r.ms}ms - model=${r.model} - dim=${r.dim}`;
            } else {
              aiStatus.textContent = `Selftest OFF - ${r.kind} - ${r.ms}ms - ${r.error}`;
            }
          }
          await refreshStatus();
        } catch (e) {
          if (aiStatus) aiStatus.textContent = `Selftest erreur: ${e.message}`;
        } finally {
          aiTestBtn.disabled = false;
        }
      });
    }

    // initial status + polling
    refreshStatus().catch(() => {});
    setInterval(() => refreshStatus().catch(() => {}), 2000);

    setDetailEmpty();
    loadMessages().catch(() => {});
  }

  document.addEventListener("DOMContentLoaded", () => {
    bootGlobalAiPill();
    bootIndex();
    bootPst();
  });
})();


