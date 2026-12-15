function openComment(button) {
    const reply = button.dataset.compose === 'reply';
    const thread = button.closest('.comment');
    const scope = reply ? thread : button.parentElement;
    const slot = scope.querySelector(':scope > [data-composer-slot]');
    const existing = slot.querySelector('textarea');
    if (existing) {
        existing.focus();
        return;
    }
    const file = button.closest('[data-file]');
    const {side, line = ''} = button.dataset;
    const form = document.querySelector('#comment-composer').content.firstElementChild.cloneNode(true);
    if (file) {
        form.elements.path.value = file.dataset.file;
        form.elements.full.value = file.dataset.full || '0';
    }
    form.elements.action.value = reply ? 'reply' : 'comment';
    form.elements.comment_id.value = button.dataset.thread || '';
    form.elements.side.value = side || '';
    form.elements.line.value = line;
    const label = form.querySelector('[data-composer-label]');
    if (reply) {
        label.textContent = 'Reply';
        form.querySelector('[data-compose-kind]').remove();
        form.querySelector('[data-post-compose]').textContent = 'Post reply';
        thread.querySelector(':scope > details').open = true;
    } else {
        label.textContent = line ? 'Comment on line ' + line : 'File comment';
    }
    form.querySelector('[data-cancel-compose]').addEventListener('click', () => {
        form.remove();
        button.focus();
    });
    slot.append(form);
    form.elements.comment.focus();
}

async function loadFile(file, source = file.dataset.url) {
    if (file.hasAttribute('aria-busy')) return;
    file.setAttribute('aria-busy', 'true');
    const url = new URL(source, location.href);
    url.searchParams.set('fragment', '1');
    const status = document.createElement('p');
    status.className = 'panel';
    status.setAttribute('role', 'status');
    status.textContent = 'Loading diff…';
    file.replaceChildren(status);
    try {
        const response = await fetch(url);
        if (!response.ok || response.redirected) throw new Error();
        file.innerHTML = await response.text();
        file.dataset.loaded = '';
        file.dataset.full = url.searchParams.get('full') || '0';
        file.dataset.url = url.href;
    } catch {
        delete file.dataset.loaded;
        status.textContent = 'Could not load this diff. ';
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.textContent = 'Retry';
        retry.addEventListener('click', () => loadFile(file, url.href));
        status.append(retry);
    } finally {
        file.removeAttribute('aria-busy');
    }
}

document.addEventListener('toggle', event => {
    const panel = event.target;
    if (!panel.open || !(panel instanceof HTMLDetailsElement)) return;
    const file = panel.querySelector(':scope > [data-file]');
    if (file && !file.hasAttribute('data-loaded')) loadFile(file);
}, true);

document.addEventListener('click', event => {
    const comment = event.target.closest('button[data-compose]');
    if (comment) {
        openComment(comment);
    } else {
        const context = event.target.closest('a[data-file-context]');
        if (context && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            event.preventDefault();
            loadFile(context.closest('[data-file]'), context.href);
        }
    }
});

for (const browser of document.querySelectorAll('[data-commit-browser]')) {
    const dialog = browser.closest('dialog');
    const revision = dialog.id === 'revision-dialog';
    const search = browser.querySelector('[data-commit-search]');
    const results = browser.querySelector('[data-commit-results]');
    const status = browser.querySelector('[data-commit-status]');
    const more = browser.querySelector('[data-commit-more]');
    let field, endpoint, pending, timer, offset;

    async function fetchCommits(append = false) {
        pending?.abort();
        const controller = new AbortController();
        pending = controller;
        if (!append) results.replaceChildren();
        more.hidden = true;
        status.textContent = 'Loading commits…';
        const url = new URL(endpoint, location.href);
        url.searchParams.set('q', search.value);
        url.searchParams.set('offset', append ? offset : 0);
        try {
            const response = await fetch(url, {signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            if (controller.signal.aborted) return;
            for (const commit of data.commits) {
                const item = document.createElement('li');
                const button = document.createElement('button');
                button.type = 'button';
                const title = document.createElement('strong');
                title.textContent = commit.subject || '(No commit message)';
                const meta = document.createElement('small');
                const date = new Date(commit.date).toLocaleString(undefined, {
                    dateStyle: 'medium', timeStyle: 'short',
                });
                meta.textContent = [
                    commit.oid.slice(0, 10), commit.branch || 'No branch label',
                    commit.author, date,
                ].join(' · ');
                button.append(title, meta);
                button.addEventListener('click', () => {
                    const selected = field.querySelector('[data-selected-commit]');
                    const manual = field.querySelector('[data-manual-commit]');
                    manual.querySelector('input').value = commit.oid;
                    manual.hidden = true;
                    selected.hidden = false;
                    const summary = selected.querySelector('output');
                    summary.textContent = `${commit.oid.slice(0, 8)} · ${title.textContent}`;
                    summary.title = `${commit.oid} · ${title.textContent}`;
                    if (revision) dialog.querySelector('[data-publish-revision]').focus();
                    else dialog.close();
                });
                item.append(button);
                results.append(item);
            }
            offset = data.next_offset;
            more.hidden = offset === null;
            status.textContent = results.children.length ? '' : 'No matching commits in recent history.';
        } catch {
            if (!controller.signal.aborted) status.textContent = 'Could not load commits. Edit the search to retry.';
        }
    }

    function openPicker() {
        search.value = '';
        dialog.showModal();
        search.focus();
        fetchCommits();
    }

    if (revision) {
        field = dialog.querySelector('.commit-field');
        endpoint = dialog.dataset.endpoint;
        document.querySelector('[data-add-revision]').addEventListener('click', openPicker);
        dialog.querySelector('[data-close-revision]').addEventListener('click', () => dialog.close());
        search.addEventListener('keydown', event => {
            if (event.key === 'Enter') event.preventDefault();
        });
    } else document.addEventListener('click', event => {
        const trigger = event.target.closest('button[data-pick-commit]');
        if (!trigger) return;
        endpoint = trigger.form.querySelector('[data-repo-select]').selectedOptions[0]?.dataset.commitUrl;
        if (!endpoint) return;
        field = trigger.closest('.commit-field');
        dialog.querySelector('h2').textContent =
            trigger.getAttribute('aria-label').replace('Browse commits', 'Choose commit');
        openPicker();
    });
    more.addEventListener('click', () => fetchCommits(true));
    search.addEventListener('input', () => {
        pending?.abort();
        clearTimeout(timer);
        timer = setTimeout(fetchCommits, 180);
    });
    dialog.addEventListener('close', () => {
        pending?.abort();
        clearTimeout(timer);
    });
}

for (const field of document.querySelectorAll('.commit-field')) {
    const edit = field.querySelector('[data-edit-commit]');
    edit.addEventListener('click', () => {
        edit.parentElement.hidden = true;
        const manual = field.querySelector('[data-manual-commit]');
        manual.hidden = false;
        const input = manual.querySelector('input');
        input.focus();
        input.select();
    });
}
