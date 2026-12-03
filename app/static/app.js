/**
 * RepoChat Vanilla Frontend Controller
 * Manages repository loading, commit-SHA caching UI, live semantic index polling,
 * Server-Sent Events (SSE) streaming, clickable citations, and repository reset.
 */

document.addEventListener("DOMContentLoaded", () => {
    // DOM Elements
    const loadRepoForm = document.getElementById("load-repo-form");
    const repoUrlInput = document.getElementById("repo-url-input");
    const loadBtn = document.getElementById("load-btn");
    const loadBtnText = document.getElementById("load-btn-text");
    const loadBtnSpinner = document.getElementById("load-btn-spinner");
    const loadFeedback = document.getElementById("load-feedback");

    const activeRepoBadge = document.getElementById("active-repo-badge");
    const activeRepoName = document.getElementById("active-repo-name");
    const indexStatusBadge = document.getElementById("index-status-badge");
    const indexStatusSpinner = document.getElementById("index-status-spinner");
    const indexStatusText = document.getElementById("index-status-text");

    const repoInfoCard = document.getElementById("repo-info-card");
    const infoRepoId = document.getElementById("info-repo-id");
    const infoCommitSha = document.getElementById("info-commit-sha");
    const infoFilesCount = document.getElementById("info-files-count");
    const infoStatus = document.getElementById("info-status");
    const infoIndexState = document.getElementById("info-index-state");
    const reindexBtn = document.getElementById("reindex-btn");
    const resetRepoBtn = document.getElementById("reset-repo-btn");

    const messagesContainer = document.getElementById("messages-container");
    const chatForm = document.getElementById("chat-form");
    const userInput = document.getElementById("user-input");
    const sendBtn = document.getElementById("send-btn");
    const promptChips = document.querySelectorAll(".prompt-chip");
    const quickPillButtons = document.querySelectorAll(".pill-btn");

    // Citation Modal Elements
    const citationModal = document.getElementById("citation-modal");
    const modalFileTitle = document.getElementById("modal-file-title");
    const modalLineBadge = document.getElementById("modal-line-badge");
    const modalCodeBody = document.getElementById("modal-code-body");
    const modalCloseBtn = document.getElementById("modal-close-btn");

    // Application State
    let activeRepoId = null;
    let conversationHistory = [];
    let indexPollTimer = null;

    // Escape HTML to prevent XSS from untrusted repo content or errors
    function escapeHtml(str) {
        return String(str ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    // Sanitize rendered Markdown HTML by stripping dangerous tags and event handlers
    function sanitizeRenderedHtml(html) {
        const template = document.createElement("template");
        template.innerHTML = html;
        const dangerousTags = template.content.querySelectorAll("script, iframe, object, embed, form");
        dangerousTags.forEach((el) => el.remove());
        template.content.querySelectorAll("*").forEach((el) => {
            for (const attr of Array.from(el.attributes)) {
                const name = attr.name.toLowerCase();
                const val = attr.value.trim().toLowerCase();
                if (name.startsWith("on") || val.startsWith("javascript:")) {
                    el.removeAttribute(attr.name);
                }
            }
        });
        return template.innerHTML;
    }

    // Helper: Show feedback message
    function showFeedback(message, isError = false) {
        loadFeedback.textContent = message;
        loadFeedback.style.display = "block";
        loadFeedback.className = isError ? "feedback-msg feedback-error" : "feedback-msg feedback-success";
    }

    // Helper: Scroll chat to bottom
    function scrollToBottom() {
        messagesContainer.scrollTop = messagesContainer.scrollHeight;
    }

    // Helper: Format [path:start-end] citations into clickable buttons
    function formatCitations(html) {
        const citationRegex = /\[([a-zA-Z0-9_\-\.\/]+):(\d+)(?:-(\d+))?\]/g;
        return html.replace(citationRegex, (_, filePath, startLine, endLine) => {
            const safePath = escapeHtml(filePath);
            const start = Number(startLine);
            const end = endLine ? Number(endLine) : start;
            const label = endLine ? `${safePath}:${start}-${end}` : `${safePath}:${start}`;
            return (
                `<button type="button" class="citation-pill" ` +
                `data-file="${safePath}" data-start="${start}" data-end="${end}" ` +
                `title="Click to inspect ${safePath} lines ${start}-${end}">📄 ${label}</button>`
            );
        });
    }

    // Render live semantic index progress badge and sidebar status
    function renderIndexStatus(statusData) {
        if (!statusData) return;
        const state = statusData.state || "not_started";
        const progress = Number(statusData.progress || 0);
        const filesDone = Number(statusData.files_done || 0);
        const filesTotal = Number(statusData.files_total || 0);
        const chunksTotal = Number(statusData.chunks_total || 0);

        indexStatusBadge.style.display = "inline-flex";

        if (state === "ready") {
            indexStatusBadge.className = "badge status-ready";
            indexStatusSpinner.style.display = "none";
            indexStatusText.textContent = "Semantic Search Ready";
            indexStatusBadge.title = `${filesTotal} files indexed (${chunksTotal} chunks)`;
            infoIndexState.textContent = `Ready (${chunksTotal} chunks)`;
            infoIndexState.className = "info-val text-success";
            stopIndexPolling();
        } else if (state === "indexing") {
            indexStatusBadge.className = "badge status-indexing";
            indexStatusSpinner.style.display = "inline-block";
            indexStatusText.textContent = `Indexing codebase for semantic search... (${progress}%)`;
            indexStatusBadge.title = `${filesDone}/${filesTotal} files processed`;
            infoIndexState.textContent = `Indexing ${progress}% (${filesDone}/${filesTotal})`;
            infoIndexState.className = "info-val";
        } else if (state === "queued") {
            indexStatusBadge.className = "badge status-indexing";
            indexStatusSpinner.style.display = "inline-block";
            indexStatusText.textContent = `Indexing codebase for semantic search... (0%)`;
            indexStatusBadge.title = "Queued for background worker";
            infoIndexState.textContent = "Queued (Waiting for worker)";
            infoIndexState.className = "info-val";
        } else if (state === "failed") {
            indexStatusBadge.className = "badge status-error";
            indexStatusSpinner.style.display = "none";
            indexStatusText.textContent = "Semantic Indexing Failed";
            indexStatusBadge.title = statusData.error || "Unknown indexing error";
            infoIndexState.textContent = "Failed (Using grep fallback)";
            infoIndexState.className = "info-val";
            stopIndexPolling();
        } else {
            indexStatusBadge.className = "badge status-neutral";
            indexStatusSpinner.style.display = "none";
            indexStatusText.textContent = "Chat Ready (Index Not Started)";
            infoIndexState.textContent = "Not Started";
            infoIndexState.className = "info-val";
        }
    }

    function stopIndexPolling() {
        if (indexPollTimer !== null) {
            clearInterval(indexPollTimer);
            indexPollTimer = null;
        }
    }

    async function fetchAndRenderIndexStatus(repoId) {
        try {
            const res = await fetch(`/repos/${encodeURIComponent(repoId)}/index-status`);
            if (!res.ok) return;
            const statusData = await res.json();
            if (activeRepoId === repoId) {
                renderIndexStatus(statusData);
            }
        } catch (err) {
            // Silently ignore transient polling errors
        }
    }

    function startIndexPolling(repoId, initialStatus = null) {
        stopIndexPolling();
        if (initialStatus) {
            renderIndexStatus(initialStatus);
            if (initialStatus.state === "ready" || initialStatus.state === "failed") {
                return;
            }
        } else {
            fetchAndRenderIndexStatus(repoId);
        }

        indexPollTimer = setInterval(() => {
            if (!activeRepoId || activeRepoId !== repoId) {
                stopIndexPolling();
                return;
            }
            fetchAndRenderIndexStatus(repoId);
        }, 1000);
    }

    // Set Active Repository in UI
    function activateRepository(repoData) {
        activeRepoId = repoData.repo_id;
        conversationHistory = [];
        activeRepoName.textContent = `${repoData.owner}/${repoData.repo}`;

        const dot = activeRepoBadge.querySelector(".status-dot");
        dot.className = "status-dot dot-active";

        infoRepoId.textContent = repoData.repo_id;
        infoCommitSha.textContent = repoData.commit_sha && repoData.commit_sha !== "unknown"
            ? repoData.commit_sha.slice(0, 10)
            : "local";
        infoFilesCount.textContent = `${repoData.file_count || 0} files`;
        infoStatus.textContent = "Chat Unlocked";
        repoInfoCard.style.display = "block";

        userInput.disabled = false;
        sendBtn.disabled = false;
        userInput.placeholder = `Ask about ${repoData.owner}/${repoData.repo}...`;
        userInput.focus();

        startIndexPolling(repoData.repo_id, repoData.index_status || null);

        const cacheNote = repoData.cached && !repoData.commit_changed
            ? " (loaded from cache — no re-clone needed)"
            : "";
        appendSystemMessage(
            `Repository **${repoData.owner}/${repoData.repo}** is active${cacheNote}! ` +
            `Files are on disk and chat is unlocked.`
        );
    }

    // Reset UI back to clean state
    function clearActiveRepositoryUI() {
        stopIndexPolling();
        activeRepoId = null;
        conversationHistory = [];

        activeRepoName.textContent = "No Repo Loaded";
        const dot = activeRepoBadge.querySelector(".status-dot");
        dot.className = "status-dot dot-inactive";

        indexStatusBadge.style.display = "none";
        repoInfoCard.style.display = "none";
        repoUrlInput.value = "";

        userInput.value = "";
        userInput.disabled = true;
        userInput.placeholder = "Ask a question about the repository... (Shift+Enter for new line)";
        sendBtn.disabled = true;

        messagesContainer.innerHTML = `
            <div class="message-row agent-row">
                <div class="avatar">🤖</div>
                <div class="message-bubble agent-bubble">
                    <h3>Welcome to RepoChat!</h3>
                    <p>Repository session cleared. Load a public GitHub repository using the sidebar, or click <strong>sample_repo (Local)</strong> to start a new session.</p>
                </div>
            </div>
        `;
    }

    // Handle Repository Loading Form
    loadRepoForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const url = repoUrlInput.value.trim();
        if (!url) return;

        // Check for local repo shortcut
        if (url === "local://sample_repo" || url === "sample_repo") {
            try {
                const res = await fetch("/repos/sample_repo");
                if (res.ok) {
                    const data = await res.json();
                    activateRepository(data);
                    showFeedback("Local sample_repo loaded successfully!");
                    return;
                }
            } catch (err) {
                showFeedback("Could not load sample_repo: " + err, true);
                return;
            }
        }

        // Loading state
        loadBtn.disabled = true;
        loadBtnText.textContent = "Checking & Loading...";
        loadBtnSpinner.style.display = "inline-block";
        loadFeedback.style.display = "none";

        try {
            const response = await fetch("/repos", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ url: url }),
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.detail || "Failed to clone repository.");
            }

            activateRepository(data);
            showFeedback(data.message || "Repository cloned! Chat unlocked.");
        } catch (err) {
            showFeedback(err.message, true);
        } finally {
            loadBtn.disabled = false;
            loadBtnText.textContent = "Load Repository";
            loadBtnSpinner.style.display = "none";
        }
    });

    // Re-index button handler
    reindexBtn.addEventListener("click", async () => {
        if (!activeRepoId) return;
        reindexBtn.disabled = true;
        try {
            const res = await fetch(`/repos/${encodeURIComponent(activeRepoId)}/reindex`, {
                method: "POST",
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || "Failed to start reindex.");
            startIndexPolling(activeRepoId, data.index_status);
            showFeedback("Reindexing job queued for background worker.");
        } catch (err) {
            showFeedback(err.message, true);
        } finally {
            reindexBtn.disabled = false;
        }
    });

    // Reset Repo button handler
    resetRepoBtn.addEventListener("click", async () => {
        if (!activeRepoId) return;
        resetRepoBtn.disabled = true;
        const targetRepo = activeRepoId;
        try {
            const res = await fetch(`/repos/${encodeURIComponent(targetRepo)}`, {
                method: "DELETE",
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || "Failed to reset repository.");
            clearActiveRepositoryUI();
            showFeedback(data.message || `Repository '${targetRepo}' reset.`);
        } catch (err) {
            showFeedback(err.message, true);
        } finally {
            resetRepoBtn.disabled = false;
        }
    });

    // Quick Pill Buttons
    quickPillButtons.forEach((btn) => {
        btn.addEventListener("click", () => {
            const targetUrl = btn.dataset.url;
            repoUrlInput.value = targetUrl;
            loadRepoForm.dispatchEvent(new Event("submit"));
        });
    });

    // Suggested Prompt Chips
    promptChips.forEach((chip) => {
        chip.addEventListener("click", () => {
            if (!activeRepoId) {
                showFeedback("Please load a repository first!", true);
                return;
            }
            userInput.value = chip.textContent;
            chatForm.dispatchEvent(new Event("submit"));
        });
    });

    // Clickable Citation Preview Modal Logic
    async function openCitationModal(filePath, startLine, endLine) {
        if (!activeRepoId) return;
        modalFileTitle.textContent = filePath;
        modalLineBadge.textContent = startLine === endLine ? `Line ${startLine}` : `Lines ${startLine}-${endLine}`;
        modalCodeBody.innerHTML = '<div class="modal-loading">Loading source lines...</div>';
        citationModal.style.display = "flex";

        try {
            const params = new URLSearchParams({
                path: filePath,
                start_line: String(startLine),
                end_line: String(endLine),
                context: "15",
            });
            const res = await fetch(`/repos/${encodeURIComponent(activeRepoId)}/file?${params.toString()}`);
            const data = await res.json();
            if (!res.ok) {
                throw new Error(data.detail || "Unable to load cited file.");
            }

            modalCodeBody.innerHTML = "";
            let firstHighlightedEl = null;

            for (const lineObj of data.lines || []) {
                const row = document.createElement("div");
                const isHighlighted =
                    lineObj.num >= data.highlight_start && lineObj.num <= data.highlight_end;
                row.className = isHighlighted ? "code-line highlighted" : "code-line";

                const numSpan = document.createElement("span");
                numSpan.className = "line-num";
                numSpan.textContent = String(lineObj.num);

                const textSpan = document.createElement("span");
                textSpan.className = "line-text";
                textSpan.textContent = lineObj.text;

                row.appendChild(numSpan);
                row.appendChild(textSpan);
                modalCodeBody.appendChild(row);

                if (isHighlighted && !firstHighlightedEl) {
                    firstHighlightedEl = row;
                }
            }

            if (firstHighlightedEl) {
                firstHighlightedEl.scrollIntoView({ block: "center" });
            }
        } catch (err) {
            modalCodeBody.innerHTML = "";
            const errBox = document.createElement("div");
            errBox.className = "modal-loading";
            errBox.style.color = "#f85149";
            errBox.textContent = `Could not preview file: ${err.message}`;
            modalCodeBody.appendChild(errBox);
        }
    }

    function closeCitationModal() {
        citationModal.style.display = "none";
    }

    modalCloseBtn.addEventListener("click", closeCitationModal);
    citationModal.addEventListener("click", (e) => {
        if (e.target === citationModal) closeCitationModal();
    });
    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && citationModal.style.display !== "none") {
            closeCitationModal();
        }
    });

    // Event delegation for clicking any rendered citation pill
    messagesContainer.addEventListener("click", (e) => {
        const pill = e.target.closest(".citation-pill");
        if (!pill) return;
        const filePath = pill.dataset.file;
        const startLine = Number(pill.dataset.start || 1);
        const endLine = Number(pill.dataset.end || startLine);
        if (filePath) {
            openCitationModal(filePath, startLine, endLine);
        }
    });

    // Append Message to UI
    function appendMessage(role, rawContent) {
        const row = document.createElement("div");
        row.className = `message-row ${role === "user" ? "user-row" : "agent-row"}`;

        const avatar = document.createElement("div");
        avatar.className = "avatar";
        avatar.textContent = role === "user" ? "👤" : "⚡";

        const bubble = document.createElement("div");
        bubble.className = `message-bubble ${role === "user" ? "user-bubble" : "agent-bubble"}`;

        if (role === "user") {
            bubble.textContent = rawContent;
        } else {
            const parsedHtml = sanitizeRenderedHtml(marked.parse(rawContent));
            bubble.innerHTML = formatCitations(parsedHtml);
        }

        row.appendChild(avatar);
        row.appendChild(bubble);
        messagesContainer.appendChild(row);
        scrollToBottom();

        bubble.querySelectorAll("pre code").forEach((block) => {
            hljs.highlightElement(block);
        });

        return bubble;
    }

    function appendSystemMessage(text) {
        const row = document.createElement("div");
        row.className = "message-row agent-row";
        row.innerHTML = `
            <div class="avatar">⚡</div>
            <div class="message-bubble agent-bubble">
                ${marked.parse(text)}
            </div>
        `;
        messagesContainer.appendChild(row);
        scrollToBottom();
    }

    function renderChatError(container, errorMsg, errorCode = "error") {
        container.innerHTML = "";
        const banner = document.createElement("div");
        banner.className = errorCode === "rate_limit" ? "rate-limit-banner" : "error-banner";
        const prefix = errorCode === "rate_limit" ? "⏳ Rate Limit Reached: " : "⚠️ Error: ";
        banner.textContent = prefix + errorMsg;
        container.appendChild(banner);
    }

    // Handle Enter key in textarea
    userInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            chatForm.dispatchEvent(new Event("submit"));
        }
    });

    // Handle Chat Submission with Server-Sent Events (SSE)
    chatForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const messageText = userInput.value.trim();
        if (!messageText || !activeRepoId) return;

        appendMessage("user", messageText);
        conversationHistory.push({ role: "user", content: messageText });
        userInput.value = "";

        userInput.disabled = true;
        sendBtn.disabled = true;

        const agentRow = document.createElement("div");
        agentRow.className = "message-row agent-row";

        const avatar = document.createElement("div");
        avatar.className = "avatar";
        avatar.textContent = "⚡";

        const bubble = document.createElement("div");
        bubble.className = "message-bubble agent-bubble";

        const toolsContainer = document.createElement("div");
        toolsContainer.className = "tools-execution-tray";

        const answerContainer = document.createElement("div");
        answerContainer.className = "answer-content";
        answerContainer.innerHTML = '<span class="status-thinking"><em>Thinking &amp; exploring codebase...</em></span>';

        bubble.appendChild(toolsContainer);
        bubble.appendChild(answerContainer);
        agentRow.appendChild(avatar);
        agentRow.appendChild(bubble);
        messagesContainer.appendChild(agentRow);
        scrollToBottom();

        try {
            const response = await fetch("/chat", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    repo_id: activeRepoId,
                    message: messageText,
                    history: conversationHistory.slice(-6),
                }),
            });

            if (!response.ok) {
                const errData = await response.json();
                throw new Error(errData.detail || "Server error occurred.");
            }

            const reader = response.body.getReader();
            const decoder = new TextDecoder("utf-8");
            let buffer = "";

            while (true) {
                const { value, done } = await reader.read();
                if (done) break;

                buffer += decoder.decode(value, { stream: true });
                const lines = buffer.split("\n\n");
                buffer = lines.pop();

                for (const block of lines) {
                    if (!block.trim()) continue;

                    let eventType = "message";
                    let eventData = "";

                    for (const line of block.split("\n")) {
                        if (line.startsWith("event: ")) {
                            eventType = line.slice(7).trim();
                        } else if (line.startsWith("data: ")) {
                            eventData = line.slice(6).trim();
                        }
                    }

                    if (!eventData) continue;
                    const parsed = JSON.parse(eventData);

                    if (eventType === "tool_call") {
                        const toolPill = document.createElement("div");
                        toolPill.className = "tool-pill";
                        const argKey = Object.keys(parsed.args || {}).filter((k) => k !== "repo_id")[0];
                        const argVal = argKey ? parsed.args[argKey] : "";
                        toolPill.innerHTML = `⚙️ <strong>${escapeHtml(parsed.tool)}</strong>(${argVal ? `"${escapeHtml(argVal)}"` : ""})`;
                        toolsContainer.appendChild(toolPill);
                        scrollToBottom();
                    } else if (eventType === "answer") {
                        const finalHtml = sanitizeRenderedHtml(marked.parse(parsed.answer || ""));
                        answerContainer.innerHTML = formatCitations(finalHtml);

                        answerContainer.querySelectorAll("pre code").forEach((el) => {
                            hljs.highlightElement(el);
                        });

                        conversationHistory.push({ role: "assistant", content: parsed.answer });
                        scrollToBottom();
                    } else if (eventType === "error") {
                        renderChatError(answerContainer, parsed.error || "Unknown error", parsed.code);
                        scrollToBottom();
                    }
                }
            }
        } catch (err) {
            renderChatError(answerContainer, err.message, "error");
        } finally {
            userInput.disabled = false;
            sendBtn.disabled = false;
            userInput.focus();
            scrollToBottom();
        }
    });
});
