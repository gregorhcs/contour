const commentDialog = document.querySelector('#comment-dialog');

function openComment(button) {
    const file = button.closest('[data-file]');
    const {side, line = ''} = button.dataset;
    const form = commentDialog.querySelector('form');
    form.elements.path.value = file.dataset.file;
    form.elements.full.value = file.dataset.full || '0';
    form.elements.side.value = side;
    form.elements.line.value = line;
    form.elements.comment.value = '';
    const snapshot = side === '0' ? 'Base' : 'Revision ' + side;
    commentDialog.querySelector('h2').textContent =
        (line ? 'Comment on line ' + line : 'Add file comment') + ' · ' + snapshot;
    commentDialog.showModal();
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
    const comment = event.target.closest('button[data-comment]');
    if (comment) {
        openComment(comment);
    } else if (event.target.closest('button[data-close]')) {
        commentDialog.close();
    } else {
        const context = event.target.closest('a[data-file-context]');
        if (context && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
            event.preventDefault();
            loadFile(context.closest('[data-file]'), context.href);
        }
    }
});

const picker = document.querySelector('#commit-picker');
if (picker) {
    const search = picker.querySelector('[data-commit-search]');
    const results = picker.querySelector('[data-commit-results]');
    const status = picker.querySelector('[data-commit-status]');
    const more = picker.querySelector('[data-commit-more]');
    let input, endpoint, pending, timer, offset;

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
                    input.value = commit.oid;
                    picker.close();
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

    document.addEventListener('click', event => {
        const trigger = event.target.closest('button[data-pick-commit]');
        if (!trigger) return;
        endpoint = trigger.dataset.pickCommit ||
            trigger.form.querySelector('[data-repo-select]').selectedOptions[0]?.dataset.commitUrl;
        if (!endpoint) return;
        input = trigger.closest('.commit-field').querySelector('input');
        picker.querySelector('h2').textContent =
            trigger.getAttribute('aria-label').replace('Browse commits', 'Choose commit');
        search.value = '';
        picker.showModal();
        search.focus();
        fetchCommits();
    });
    more.addEventListener('click', () => fetchCommits(true));
    search.addEventListener('input', () => {
        pending?.abort();
        clearTimeout(timer);
        timer = setTimeout(fetchCommits, 180);
    });
    picker.addEventListener('close', () => {
        pending?.abort();
        clearTimeout(timer);
    });
}
