/**
 * RepoChat Vanilla Frontend Controller
 * Manages repository loading, Server-Sent Events (SSE) streaming, citations, and UI state.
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

    const repoInfoCard = document.getElementById("repo-info-card");
    const infoRepoId = document.getElementById("info-repo-id");
    const infoCommitSha = document.getElementById("info-commit-sha");
    const infoFilesCount = document.getElementById("info-files-count");
    const infoStatus = document.getElementById("info-status");

    const messagesContainer = document.getElementById("messages-container");
    const chatForm = document.getElementById("chat-form");
    const userInput = document.getElementById("user-input");
    const sendBtn = document.getElementById("send-btn");
    const promptChips = document.querySelectorAll(".prompt-chip");
    const quickPillButtons = document.querySelectorAll(".pill-btn");

    // Application State
    let activeRepoId = null;
    let conversationHistory = [];

    // Check if sample_repo is already present on disk
    fetch("/repos/sample_repo")
        .then((res) => (res.ok ? res.json() : null))
        .then((data) => {
            if (data) {
                console.log("Local sample_repo detected and available.");
            }
        })
        .catch(() => {});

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

    // Helper: Format line citations into highlighted pills
    function formatCitations(html) {
        // Match [file_path:start-end] or [file_path:line]
        const citationRegex = /\[([a-zA-Z0-9_\-\.\/]+:\d+(?:-\d+)?)\]/g;
        return html.replace(citationRegex, '<span class="citation-pill">📄 $1</span>');
    }

    // Set Active Repository in UI
    function activateRepository(repoData) {
        activeRepoId = repoData.repo_id;
        activeRepoName.textContent = `${repoData.owner}/${repoData.repo}`;
        
        const dot = activeRepoBadge.querySelector(".status-dot");
        dot.className = "status-dot dot-active";

        indexStatusBadge.style.display = "inline-flex";

        infoRepoId.textContent = repoData.repo_id;
        infoCommitSha.textContent = repoData.commit_sha ? repoData.commit_sha.slice(0, 10) : "local";
        infoFilesCount.textContent = `${repoData.file_count || 0} files`;
        infoStatus.textContent = "Chat Unlocked";
        repoInfoCard.style.display = "block";

        userInput.disabled = false;
        sendBtn.disabled = false;
        userInput.placeholder = `Ask about ${repoData.owner}/${repoData.repo}...`;
        userInput.focus();

        appendSystemMessage(
            `Repository **${repoData.owner}/${repoData.repo}** is loaded! Files are on disk and chat is unlocked. ` +
            `Ask any question below.`
        );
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
        loadBtnText.textContent = "Cloning Repository...";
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
            const parsedHtml = marked.parse(rawContent);
            bubble.innerHTML = formatCitations(parsedHtml);
        }

        row.appendChild(avatar);
        row.appendChild(bubble);
        messagesContainer.appendChild(row);
        scrollToBottom();

        // Apply syntax highlighting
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

    // Auto-expand textarea on typing & handle Enter key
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

        // Display user message
        appendMessage("user", messageText);
        conversationHistory.push({ role: "user", content: messageText });
        userInput.value = "";

        // Disable input during streaming
        userInput.disabled = true;
        sendBtn.disabled = true;

        // Create Agent response placeholder
        const agentRow = document.createElement("div");
        agentRow.className = "message-row agent-row";

        const avatar = document.createElement("div");
        avatar.className = "avatar";
        avatar.textContent = "⚡";

        const bubble = document.createElement("div");
        bubble.className = "message-bubble agent-bubble";

        // Container for live tool invocations
        const toolsContainer = document.createElement("div");
        toolsContainer.className = "tools-execution-tray";

        // Answer container
        const answerContainer = document.createElement("div");
        answerContainer.className = "answer-content";
        answerContainer.innerHTML = '<span class="status-thinking"><em>Thinking & exploring codebase...</em></span>';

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
                    history: conversationHistory.slice(-6), // last 6 turns context
                }),
            });

            if (!response.ok) {
                const errData = await response.json();
                throw new Error(errData.detail || "Server error occurred.");
            }

            // Stream SSE chunks using ReadableStream reader
            const reader = response.body.getReader();
            const decoder = new TextDecoder("utf-8");
            let buffer = "";

            while (true) {
                const { value, done } = await reader.read();
                if (done) break;

                buffer += decoder.decode(value, { stream: true });
                const lines = buffer.split("\n\n");
                buffer = lines.pop(); // keep last incomplete chunk

                for (const block of lines) {
                    if (!block.trim()) continue;

                    let eventType = "message";
                    let eventData = "";

                    const blockLines = block.split("\n");
                    for (const line of blockLines) {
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
                        const argKey = Object.keys(parsed.args || {}).filter(k => k !== "repo_id")[0];
                        const argVal = argKey ? parsed.args[argKey] : "";
                        toolPill.innerHTML = `⚙️ <strong>${parsed.tool}</strong>(${argVal ? `"${argVal}"` : ""})`;
                        toolsContainer.appendChild(toolPill);
                        scrollToBottom();
                    } else if (eventType === "answer") {
                        const finalHtml = marked.parse(parsed.answer || "");
                        answerContainer.innerHTML = formatCitations(finalHtml);

                        // Code syntax highlighting
                        answerContainer.querySelectorAll("pre code").forEach((el) => {
                            hljs.highlightElement(el);
                        });

                        conversationHistory.push({ role: "assistant", content: parsed.answer });
                        scrollToBottom();
                    } else if (eventType === "error") {
                        answerContainer.innerHTML = `<span style="color: #f85149;">⚠️ <strong>Error:</strong> ${parsed.error}</span>`;
                        scrollToBottom();
                    }
                }
            }
        } catch (err) {
            answerContainer.innerHTML = `<span style="color: #f85149;">⚠️ <strong>Error:</strong> ${err.message}</span>`;
        } finally {
            userInput.disabled = false;
            sendBtn.disabled = false;
            userInput.focus();
            scrollToBottom();
        }
    });
});
