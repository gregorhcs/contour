for (const browser of document.querySelectorAll('[data-commit-browser]')) {
    const dialog = browser.closest('dialog');
    const revision = dialog.id === 'revision-dialog';
    const form = revision ? dialog.querySelector('form') : document.querySelector('.new-review-form');
    const repo = form.querySelector('[data-repo-select]');
    const trigger = document.querySelector(revision ? '[data-add-revision]' : '[data-pick-commit]');
    const error = form.querySelector('.selection-error');
    const find = name => browser.querySelector('[data-' + name + ']');
    const search = find('commit-search'), author = find('author'), branch = find('branch');
    const results = find('commit-results'), status = find('commit-status'), more = find('commit-more');
    const remoteStatus = find('remote-status'), refreshButton = find('refresh-remote');
    const use = find('use-commits'), clear = find('clear'), toggle = find('only-selected');
    let endpoint, remoteEndpoint, pending, refreshing, timer, offset, onlySelected, busy = false;
    let saved = new Map(), draft;

    function updateCount() {
        toggle.textContent = onlySelected ? 'Show all commits' : draft.size + ' selected';
        toggle.setAttribute('aria-pressed', onlySelected);
        toggle.disabled = !draft.size && !onlySelected;
        clear.disabled = !draft.size;
        use.disabled = !draft.size || busy;
    }

    function addRow(commit) {
        const row = document.createElement('li');
        const label = document.createElement('label');
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.checked = draft.has(commit.oid);
        box.addEventListener('change', () => {
            if (box.checked) draft.set(commit.oid, commit);
            else draft.delete(commit.oid);
            updateCount();
            if (onlySelected) showResults();
        });
        const title = document.createElement('span');
        title.textContent = commit.subject || '(No commit message)';
        const meta = document.createElement('small');
        const date = new Date(commit.date).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'});
        meta.textContent = [commit.oid.slice(0, 8), commit.branch, commit.author, date].filter(Boolean).join(' · ');
        title.append(meta);
        label.append(box, title);
        row.append(label);
        results.append(row);
    }

    function setOptions(select, values) {
        const current = select.value;
        if (current && !values.includes(current)) values.push(current);
        select.replaceChildren(select.options[0], ...values.map(value => new Option(value, value)));
        select.value = current;
    }

    async function fetchCommits(append = false, filters = false) {
        clearTimeout(timer);
        pending?.abort();
        const controller = pending = new AbortController();
        const url = new URL(endpoint, location.href);
        url.search = new URLSearchParams({q:search.value, author:author.value, branch:branch.value,
            offset:append ? offset : 0, filters:filters || author.options.length === 1 ? 1 : 0});
        status.textContent = 'Loading commits…';
        more.hidden = true;
        try {
            const response = await fetch(url, {signal:controller.signal});
            const data = await response.json();
            if (controller.signal.aborted) return;
            if (data.branches) {
                setOptions(author, data.authors);
                setOptions(branch, data.branches);
            }
            if (!append) results.replaceChildren();
            if (!response.ok) {
                status.textContent = data.error || 'Could not load commits.';
                return;
            }
            data.commits.forEach(addRow);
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
        const body = new URLSearchParams({csrf: form.elements.csrf.value});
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
                    if (!data.error && !onlySelected) fetchCommits(false, true);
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

    function showResults() {
        clearTimeout(timer);
        pending?.abort();
        results.replaceChildren();
        results.parentElement.scrollTop = 0;
        for (const input of [search, author, branch]) input.disabled = onlySelected;
        if (!onlySelected) return fetchCommits();
        draft.forEach(addRow);
        status.textContent = draft.size ? '' : 'No commits selected.';
        more.hidden = true;
    }

    function saveSelection() {
        saved = new Map(draft);
        const inputs = form.querySelector('[data-chosen]');
        inputs.replaceChildren();
        for (const value of saved.keys()) {
            const input = document.createElement('input');
            Object.assign(input, {type:'hidden', name:'commits', value});
            inputs.append(input);
        }
        const [single] = saved.values();
        const subject = trigger.querySelector('[data-selected-subject]');
        subject.textContent = saved.size > 1 ? saved.size + ' commits selected'
            : single ? single.oid.slice(0, 8) + ' · ' + single.subject : 'Choose commits';
        const title = form.elements.title;
        if (!title.value.trim() || title.value === title.dataset.commitTitle) {
            title.value = saved.size === 1 ? single.subject.slice(0, title.maxLength) : '';
            title.dataset.commitTitle = title.value;
        }
        error.hidden = true;
        dialog.close();
    }

    trigger.addEventListener('click', () => {
        const source = revision ? dialog.dataset : repo.selectedOptions[0].dataset;
        endpoint = revision ? source.endpoint : source.commitUrl;
        remoteEndpoint = source.fetchUrl;
        if (!endpoint) return;
        draft = new Map(saved);
        onlySelected = false;
        search.value = '';
        for (const select of [author, branch]) {
            select.options.length = 1;
            select.selectedIndex = 0;
        }
        error.hidden = true;
        updateCount();
        dialog.showModal();
        showResults();
        search.focus();
        refreshRemote();
    });
    dialog.addEventListener('close', () => {
        pending?.abort();
        refreshing?.abort();
        clearTimeout(timer);
    });
    repo?.addEventListener('change', () => {
        draft = new Map();
        saveSelection();
    });
    if (!revision) use.addEventListener('click', saveSelection);
    toggle.addEventListener('click', () => {
        onlySelected = !onlySelected;
        updateCount();
        showResults();
    });
    clear.addEventListener('click', () => {
        draft.clear();
        onlySelected = false;
        updateCount();
        showResults();
    });
    more.addEventListener('click', () => fetchCommits(true));
    refreshButton.addEventListener('click', () => refreshRemote(true));
    for (const select of [author, branch]) select.addEventListener('change', showResults);
    search.addEventListener('keydown', event => {
        if (event.key === 'Enter') event.preventDefault();
    });
    search.addEventListener('input', () => {
        pending?.abort();
        clearTimeout(timer);
        timer = setTimeout(showResults, 180);
    });

    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (busy) return;
        if (!(revision ? draft : saved).size) return trigger.click();
        const body = new FormData(form);
        if (revision) {
            for (const oid of draft.keys()) body.append('commits', oid);
        } else if (body.get('title') === form.elements.title.dataset.commitTitle) {
            body.set('title', ''); // Let the server choose the last commit in Git history.
        }
        busy = true;
        const submit = form.querySelector('button.primary');
        submit.disabled = true;
        error.hidden = true;
        try {
            const response = await fetch(form.getAttribute('action') || location.pathname,
                {method:'POST', body, headers:{Accept:'application/json'}});
            const result = await response.json();
            if (result.url) return location.assign(result.url);
            error.textContent = result.error || 'Could not save this selection.';
        } catch {
            error.textContent = 'Could not save this selection. Check your connection and try again.';
        }
        busy = false;
        error.hidden = false;
        submit.disabled = false;
        updateCount();
    });
}
