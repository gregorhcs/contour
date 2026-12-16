import {initBlueprints} from './blueprint.js';
import './repositories.js';

initBlueprints(document);

function openComment(button) {
    const action = button.dataset.compose;
    const item = button.closest('[data-comment-item]');
    const scope = item || button.parentElement;
    const slot = scope.querySelector(':scope > [data-composer-slot]');
    slot.hidden = false;
    if (item) item.querySelector(':scope > details').open = true;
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
        form.elements.full.value = button.closest('[data-expanded-gap]') ? '1' : file.dataset.full || '0';
    }
    form.elements.action.value = action;
    if (item) {
        form.elements.comment_id.value = button.form.elements.comment_id.value;
        form.elements.reply_id.value = button.form.elements.reply_id?.value || '';
    }
    form.elements.side.value = side || '';
    form.elements.line.value = line;
    form.elements.asset_key.value = button.dataset.assetKey || '';
    const label = form.querySelector('[data-composer-label]');
    if (action === 'edit') {
        const text = item.querySelector(':scope > details > .comment-text');
        form.classList.add('editing');
        form.elements.comment.value = text.dataset.source;
        form.elements.version.value = text.dataset.version;
        label.textContent = 'Edit comment';
        form.querySelector('[data-compose-kind]').remove();
        form.querySelector('[data-post-compose]').textContent = 'Save changes';
    } else if (action === 'reply') {
        label.textContent = 'Reply';
        form.querySelector('[data-post-compose]').textContent = 'Post reply';
    } else if (button.dataset.assetKey) {
        label.textContent = button.getAttribute('aria-label');
    } else {
        label.textContent = line ? 'Comment on line ' + line : 'File comment';
    }
    form.elements.comment.setAttribute('aria-label', label.textContent);
    form.querySelector('[data-cancel-compose]').addEventListener('click', () => {
        form.remove();
        const inspector = button.closest('.bp-inspector');
        if (inspector && !item && !inspector.querySelector('.comment')) {
            inspector.querySelector('[data-bp-close]').click();
            return;
        }
        button.focus();
    });
    form.addEventListener('submit', event => {
        event.preventDefault();
        saveComment(form, action, item, slot);
    });
    slot.append(form);
    form.elements.comment.focus();
}

// Replies are siblings in preorder. A collapsed reply hides its descendants
// until the next sibling at the same or shallower depth.
function showReplies(list) {
    let collapsedAt = Infinity;
    for (const reply of list.children) {
        const depth = Number(reply.dataset.depth);
        reply.hidden = depth > collapsedAt;
        if (!reply.hidden) collapsedAt = reply.firstElementChild.open ? Infinity : depth;
    }
}

const pendingLists = new Set();
document.addEventListener('toggle', event => {
    if (!event.target.matches('.reply > details')) return;
    const list = event.target.closest('.replies');
    if (pendingLists.has(list)) return;
    pendingLists.add(list);
    requestAnimationFrame(() => {
        pendingLists.delete(list);
        showReplies(list);
    });
}, true);

function insertReply(parent, reply) {
    const root = parent.closest('.comment');
    const list = root.querySelector(':scope > .replies');
    const depth = Number(parent.dataset.depth || 0) + 1;
    reply.dataset.depth = depth;
    reply.style.setProperty('--depth', depth);
    let next = parent === root ? null : parent.nextElementSibling;
    while (next && Number(next.dataset.depth) >= depth) next = next.nextElementSibling;
    list.insertBefore(reply, next);
    // Match the server's unread markers along the new reply's ancestry only.
    let ancestor = parent;
    while (ancestor) {
        setRead(ancestor.querySelector(':scope > .comment-tools [data-read]'), false);
        if (ancestor === root) break;
        const level = Number(ancestor.dataset.depth);
        do { ancestor = ancestor.previousElementSibling; }
        while (ancestor && Number(ancestor.dataset.depth) >= level);
        ancestor ||= root;
    }
    showReplies(list);
}

async function saveComment(form, action, item, slot) {
    if (form.hasAttribute('aria-busy')) return;
    const data = new FormData(form);
    form.querySelector('[role=alert]')?.remove();
    form.setAttribute('aria-busy', 'true');
    form.inert = true;
    try {
        const response = await fetch(location.href, {method:'POST', body:data, headers:{Accept:'application/json'}});
        if (response.redirected) throw new Error('Sign in again before saving this draft.');
        const update = await response.json();
        if (!response.ok) throw new Error(update.error);
        const time = document.querySelector('.review-times time');
        if (time) {
            time.dateTime = update.updated.replace(' ', 'T') + 'Z';
            time.textContent = update.updated_label;
        }
        let saved = item;
        if (action === 'edit') {
            const text = item.querySelector(':scope > details > .comment-text');
            text.innerHTML = update.html;
            text.dataset.source = update.source;
            text.dataset.version = update.version || '';
            const edited = item.querySelector(':scope > details [data-edited]');
            edited.hidden = !update.edited;
            edited.title = update.edited;
        } else {
            const template = document.createElement('template');
            template.innerHTML = update.html;
            saved = template.content.firstElementChild;
            if (action === 'reply') insertReply(item, saved);
            else if (slot.classList.contains('bp-draft')) {
                slot.dispatchEvent(new CustomEvent('bp-post', {detail:{saved, label:update.asset_field}}));
            } else slot.before(saved);
        }
        form.remove();
        if (saved.isConnected && saved.getClientRects().length) {
            const summary = saved.querySelector('summary');
            summary.focus({preventScroll:true});
            summary.scrollIntoView({block:'nearest'});
        }
    } catch (error) {
        const message = document.createElement('span');
        message.setAttribute('role', 'alert');
        message.textContent = error instanceof TypeError || error instanceof SyntaxError
            ? 'Could not save. Your draft is still here.' : error.message;
        form.append(message);
    } finally {
        form.inert = false;
        form.removeAttribute('aria-busy');
    }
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
        initBlueprints(file);
        file.dataset.loaded = '';
        file.dataset.full = url.searchParams.get('full') || '0';
        file.dataset.url = url.href;
        const context = file.closest('[data-file-panel]').querySelector('[data-file-context]');
        if (context) {
            context.hidden = Boolean(file.querySelector('[data-non-diffable]'));
            const full = file.dataset.full === '1';
            const contextUrl = new URL(context.href);
            contextUrl.searchParams.set('full', full ? '0' : '1');
            context.href = contextUrl;
            context.textContent = full ? 'Show changes' : 'Show full file';
        }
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

function showFile(panel, open, load = true) {
    const body = panel.querySelector('[data-file]');
    panel.querySelector('[data-file-toggle]').setAttribute('aria-expanded', String(open));
    body.hidden = !open;
    if (open && load && !body.hasAttribute('data-loaded')) loadFile(body);
}

async function expandGap(button) {
    const file = button.closest('[data-file]');
    const url = new URL(file.dataset.url, location.href);
    url.searchParams.set('gap', button.dataset.gap);
    button.disabled = true;
    try {
        const response = await fetch(url);
        if (!response.ok || response.redirected) throw new Error();
        button.insertAdjacentHTML('beforebegin', await response.text());
        button.previousElementSibling.querySelector('.line')?.focus();
        button.remove();
    } catch {
        button.textContent = 'Could not load hidden lines. Retry';
        button.disabled = false;
    }
}

document.addEventListener('click', event => {
    const dialogTrigger = event.target.closest('[data-open-dialog]');
    if (dialogTrigger) return document.getElementById(dialogTrigger.dataset.openDialog).showModal();
    const closeDialog = event.target.closest('[data-close-dialog]');
    if (closeDialog) return closeDialog.closest('dialog').close();
    const comment = event.target.closest('button[data-compose]');
    if (comment) return openComment(comment);
    const gap = event.target.closest('[data-gap]');
    if (gap) return expandGap(gap);
    const toggle = event.target.closest('[data-file-toggle]');
    if (toggle) return showFile(toggle.closest('[data-file-panel]'), toggle.getAttribute('aria-expanded') === 'false');
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const context = event.target.closest('[data-file-context], [data-asset-context]');
    if (context) {
        event.preventDefault();
        const panel = context.closest('[data-file-panel]');
        showFile(panel, true, false);
        loadFile(panel.querySelector('[data-file]'), context.href);
    }
    const outline = event.target.closest('[data-outline-file]');
    if (outline) {
        const body = Array.from(document.querySelectorAll('[data-file]')).find(file => file.dataset.file === outline.dataset.outlineFile);
        if (!body) return;
        event.preventDefault();
        document.querySelector('[data-outline-file][aria-current]')?.removeAttribute('aria-current');
        outline.setAttribute('aria-current', 'location');
        const panel = body.closest('[data-file-panel]');
        showFile(panel, true);
        panel.scrollIntoView({block: 'start'});
        panel.querySelector('[data-file-toggle]').focus({preventScroll: true});
    }
});

document.addEventListener('beforetoggle', event => {
    const menu = event.target;
    if (!menu.matches('.state-options') || event.newState !== 'open') return;
    const anchor = menu.previousElementSibling.getBoundingClientRect();
    menu.style.left = `${Math.max(8, anchor.right - 144)}px`;
    menu.style.top = `${anchor.bottom + 58 < innerHeight ? anchor.bottom + 4 : anchor.top - 48}px`;
}, true);

function setRead(button, read) {
    const file = button.dataset.read === 'file';
    const target = button.closest(file ? '[data-file-panel]' : '[data-comment-item]');
    const label = `${file ? 'Mark file' : 'Mark'} ${read ? 'unread' : 'read'}`;
    target.classList.toggle(file ? 'file-read' : 'is-read', read);
    if (file) {
        button.form.elements.value.value = read ? '0' : '1';
        if (read) showFile(target, false);
    } else {
        button.value = read ? 'read:0' : 'read:1';
        target.querySelector(':scope > details').open = !read;
    }
    button.setAttribute('aria-pressed', String(read));
    button.setAttribute('aria-label', label);
    button.title = label;
    button.querySelector('[data-mark-read]').hidden = !read;
    button.querySelector('[data-mark-unread]').hidden = read;
}

document.addEventListener('submit', async event => {
    const button = event.submitter;
    if (!button?.matches('[data-read], [data-set-status]')) return;
    event.preventDefault();
    const form = event.target;
    if (form.hasAttribute('aria-busy')) return;
    const fields = new FormData(form, button);
    const error = form.querySelector('[data-update-error]');
    error?.remove();
    form.setAttribute('aria-busy', 'true');
    try {
        const destination = form.getAttribute('action') || location.href;
        const response = await fetch(destination, {method: 'POST', body: fields, headers: {Accept: 'application/json'}});
        if (!response.ok || response.redirected) throw new Error();
        const update = await response.json();
        if (button.hasAttribute('data-read')) {
            setRead(button, update.read);
        } else {
            const menu = button.closest('.task-menu');
            const status = menu.querySelector('[data-status]');
            status.className = `state ${update.state}`;
            status.title = button.title;
            status.setAttribute('aria-label', `Change status. ${button.title}`);
            status.replaceChildren(button.firstElementChild.cloneNode(true));
            for (const option of menu.querySelectorAll('[data-set-status]')) {
                option.setAttribute('aria-pressed', String(option === button));
            }
            menu.querySelector('[popover]').hidePopover();
            status.focus();
        }
    } catch {
        const message = document.createElement('span');
        message.dataset.updateError = '';
        message.setAttribute('role', 'alert');
        message.textContent = 'Could not save. Try again.';
        form.append(message);
    } finally {
        form.removeAttribute('aria-busy');
    }
});

for (const browser of document.querySelectorAll('[data-commit-browser]')) {
    const dialog = browser.closest('dialog');
    const revision = dialog.id === 'revision-dialog';
    const search = browser.querySelector('[data-commit-search]');
    const results = browser.querySelector('[data-commit-results]');
    const status = browser.querySelector('[data-commit-status]');
    const more = browser.querySelector('[data-commit-more]');
    const baseGuide = browser.querySelector('[data-base-guide]');
    const remoteStatus = browser.querySelector('[data-remote-status]');
    const refreshButton = browser.querySelector('[data-refresh-remote]');
    let field, endpoint, remoteEndpoint, pending, refreshing, timer, offset;

    async function fetchCommits(append = false) {
        pending?.abort();
        const controller = new AbortController();
        pending = controller;
        more.hidden = true;
        status.textContent = 'Loading commits…';
        const url = new URL(endpoint, location.href);
        const base = !revision && field.querySelector('input').name === 'head'
            ? field.closest('form').elements.base.value.trim() : null;
        if (base) url.searchParams.set('base', base);
        url.searchParams.set('q', search.value);
        url.searchParams.set('offset', append ? offset : 0);
        try {
            const response = await fetch(url, {signal: controller.signal});
            if (!response.ok || response.redirected) throw new Error();
            const data = await response.json();
            if (controller.signal.aborted) return;
            if (base !== null) {
                baseGuide.hidden = false;
                baseGuide.textContent = data.base ? `Highlighted commits are ahead of Base · ${data.base.slice(0, 8)}`
                    : base ? 'Base could not be found in the local repository.' : 'Choose Base to highlight commits ahead of it.';
            }
            if (!append) results.replaceChildren();
            for (const commit of data.commits) {
                const item = document.createElement('li');
                const button = document.createElement('button');
                button.type = 'button';
                const heading = document.createElement('span');
                heading.className = 'commit-result-heading';
                const title = document.createElement('strong');
                title.textContent = commit.subject || '(No commit message)';
                heading.append(title);
                if (commit.ahead_of_base) {
                    button.classList.add('ahead-of-base');
                    const indicator = document.createElement('span');
                    indicator.className = 'commit-ahead-label';
                    indicator.textContent = 'Ahead of Base';
                    heading.append(indicator);
                }
                const meta = document.createElement('small');
                const date = new Date(commit.date).toLocaleString(undefined, {
                    dateStyle: 'medium', timeStyle: 'short',
                });
                meta.textContent = [
                    commit.oid.slice(0, 10), commit.branch || 'No branch label',
                    commit.author, date,
                ].join(' · ');
                button.append(heading, meta);
                button.addEventListener('click', () => {
                    const input = field.querySelector('input');
                    input.value = commit.oid;
                    const form = field.closest('form');
                    const reviewTitle = form.elements.namedItem('title');
                    if (input.name === 'head' && reviewTitle && !reviewTitle.value.trim()) {
                        reviewTitle.value = commit.subject.slice(0, reviewTitle.maxLength);
                        reviewTitle.dataset.commitTitle = reviewTitle.value;
                    }
                    const hash = field.querySelector('[data-selected-hash]');
                    hash.textContent = commit.oid.slice(0, 8);
                    hash.hidden = false;
                    const subject = field.querySelector('[data-selected-subject]');
                    subject.textContent = title.textContent;
                    subject.title = `${commit.oid} · ${title.textContent}`;
                    if (revision) {
                        field.querySelector('[data-manual-commit]').hidden = true;
                        field.querySelector('[data-selected-commit]').hidden = false;
                        dialog.querySelector('[data-publish-revision]').focus();
                    } else {
                        dialog.close();
                        field.querySelector('[data-pick-commit]').focus();
                    }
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

    async function refreshRemote(force = false) {
        refreshing?.abort();
        const controller = new AbortController();
        refreshing = controller;
        const url = remoteEndpoint;
        const body = new URLSearchParams({csrf: field.closest('form').elements.csrf.value});
        if (force) body.set('force', '1');
        remoteStatus.textContent = 'Checking remote for updates…';
        refreshButton.disabled = true;
        try {
            for (let attempt = 0; attempt < 36 && !controller.signal.aborted; attempt++) {
                const response = await fetch(url, {method: 'POST', body, signal: controller.signal});
                if (!response.ok || response.redirected) throw new Error();
                const data = await response.json();
                if (!data.pending) {
                    remoteStatus.textContent = data.error || `Remote checked at ${new Date(data.checked * 1000).toLocaleTimeString()}`;
                    if (!data.error) fetchCommits();
                    return;
                }
                body.delete('force');
                await new Promise(resolve => setTimeout(resolve, 900));
            }
            if (!controller.signal.aborted) remoteStatus.textContent = 'Remote check is still running. Try Refresh remote.';
        } catch {
            if (!controller.signal.aborted) remoteStatus.textContent = 'Remote check failed. Showing locally available commits.';
        } finally {
            if (refreshing === controller) refreshButton.disabled = false;
        }
    }

    function openPicker() {
        search.value = '';
        baseGuide.hidden = true;
        results.replaceChildren();
        dialog.showModal();
        search.focus();
        fetchCommits();
        refreshRemote();
    }

    if (revision) {
        field = dialog.querySelector('.commit-field');
        endpoint = dialog.dataset.endpoint;
        remoteEndpoint = dialog.dataset.fetchUrl;
        document.querySelector('[data-add-revision]').addEventListener('click', openPicker);
        dialog.querySelector('[data-close-revision]').addEventListener('click', () => dialog.close());
        search.addEventListener('keydown', event => {
            if (event.key === 'Enter') event.preventDefault();
        });
    } else document.addEventListener('click', event => {
        const trigger = event.target.closest('button[data-pick-commit]');
        if (!trigger) return;
        const repository = trigger.form.querySelector('[data-repo-select]').selectedOptions[0];
        endpoint = repository?.dataset.commitUrl;
        if (!endpoint) return;
        remoteEndpoint = repository.dataset.fetchUrl;
        field = trigger.closest('.commit-field');
        dialog.querySelector('h2').textContent = `Choose commit for ${field.querySelector('.commit-field-label').textContent}`;
        openPicker();
    });
    more.addEventListener('click', () => fetchCommits(true));
    refreshButton.addEventListener('click', () => refreshRemote(true));
    search.addEventListener('input', () => {
        pending?.abort();
        clearTimeout(timer);
        timer = setTimeout(fetchCommits, 180);
    });
    dialog.addEventListener('close', () => {
        pending?.abort();
        refreshing?.abort();
        clearTimeout(timer);
    });
}

const repositorySelect = document.querySelector('[data-repo-select]');
repositorySelect?.addEventListener('change', () => {
    const form = repositorySelect.form;
    for (const field of form.querySelectorAll('.commit-field')) {
        field.querySelector('input').value = '';
        field.querySelector('[data-selected-hash]').hidden = true;
        const subject = field.querySelector('[data-selected-subject]');
        subject.textContent = 'Choose commit';
        subject.removeAttribute('title');
    }
    const title = form.elements.namedItem('title');
    if (title.value === title.dataset.commitTitle) title.value = '';
    delete title.dataset.commitTitle;
});

repositorySelect?.form.addEventListener('submit', event => {
    for (const field of event.currentTarget.querySelectorAll('.commit-field')) {
        if (field.querySelector('input').value) continue;
        event.preventDefault();
        field.querySelector('[data-pick-commit]').click();
        break;
    }
});

for (const field of document.querySelectorAll('#revision-dialog .commit-field')) {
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
