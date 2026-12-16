const picker = document.querySelector('[data-repo-select]');
const dialog = document.querySelector('#add-repo-dialog');
const storage = document.querySelector('[data-storage]');

function bytes(size) {
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
        size /= 1024;
        unit++;
    }
    return Number(size.toFixed(2)) + ' ' + units[unit];
}

async function showStorage() {
    const option = picker.selectedOptions[0];
    storage.hidden = true;
    if (!option?.value) return;
    try {
        const response = await fetch(option.dataset.storageUrl);
        if (!response.ok) throw new Error();
        const {mode, total, lfs} = await response.json();
        if (!option.selected) return;
        storage.textContent = mode + ' · ' + bytes(total) + ' on disk' + (lfs ? ' including ' + bytes(lfs) + ' in Git LFS' : '');
    } catch {
        if (!option.selected) return;
        storage.textContent = 'Storage size unavailable';
    }
    storage.hidden = false;
}

function describeMode() {
    const {mode, limit} = dialog.querySelector('form').elements;
    limit.disabled = mode.value !== 'limit';
    dialog.querySelector('[data-limit]').hidden = limit.disabled;
    dialog.querySelector('[data-mode-note]').textContent = mode.value === 'full'
        ? 'Downloads all Git history and file contents. Large repositories may use substantial disk space.'
        : 'Downloads deferred files when opened. Requires server support for filtering.';
}

function ready(card, result) {
    const id = card.dataset.import;
    const name = card.querySelector('strong').textContent;
    const option = new Option(name, id);
    option.title = card.dataset.url;
    Object.assign(option.dataset, {commitUrl:result.commit_url, fetchUrl:result.fetch_url, storageUrl:result.storage_url});
    const empty = !picker.value;
    if (empty) picker.replaceChildren();
    picker.add(option);
    document.querySelector('.review-filters [name=repo]').add(new Option(name, id));
    picker.form.querySelector('.review-inputs').hidden = false;
    const select = () => {
        picker.value = id;
        picker.dispatchEvent(new Event('change'));
        card.remove();
    };
    if (empty || (card.hasAttribute('data-select-ready') && !picker.form.elements.base.value && !picker.form.elements.head.value)) {
        select();
    } else {
        const use = card.querySelector('[data-retry]');
        use.hidden = false;
        use.textContent = 'Use repository';
        use.onclick = select;
        card.querySelector('[data-cancel-import]')?.remove();
    }
}

async function poll(card) {
    const status = card.querySelector('[role=status]');
    try {
        const response = await fetch(card.dataset.endpoint, {cache:'no-store'});
        if (response.status === 404) return card.remove();
        if (!response.ok || response.redirected) throw new Error();
        const result = await response.json();
        const progress = card.querySelector('progress');
        card.dataset.state = result.state;
        status.textContent = result.stage + (result.percent == null || result.state === 'ready' ? '' : ' · ' + result.percent + '%');
        if (result.percent == null) progress.removeAttribute('value');
        else progress.value = result.percent;
        if (result.state === 'ready') {
            progress.hidden = true;
            return ready(card, result);
        }
        if (result.state === 'failed') {
            progress.hidden = true;
            card.querySelector('[data-retry]').hidden = false;
            const cancel = card.querySelector('[data-cancel-import]');
            if (cancel) cancel.textContent = 'Dismiss';
            return;
        }
    } catch {
        status.textContent = 'Reconnecting to check progress…';
    }
    setTimeout(() => poll(card), 1500);
}

if (picker) {
    picker.addEventListener('change', () => {
        document.querySelector('[data-select-ready]')?.removeAttribute('data-select-ready');
        showStorage();
    });
    showStorage();
    dialog.querySelector('[name=mode]').addEventListener('change', describeMode);
    for (const card of document.querySelectorAll('[data-import]')) {
        card.querySelector('[data-retry]').onclick = () => {
            const {url, mode, limit} = dialog.querySelector('form').elements;
            url.value = card.dataset.url;
            const spec = card.dataset.filter;
            mode.value = !spec ? 'full' : spec === 'blob:none' ? 'blobless' : 'limit';
            limit.value = parseInt(spec.split('=')[1]) || 1;
            describeMode();
            dialog.showModal();
        };
        if (card.dataset.state !== 'failed') poll(card);
    }
}
