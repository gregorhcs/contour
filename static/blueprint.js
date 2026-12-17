// Graph geometry stays in editor coordinates. Each revision has its own nodes
// and edges, with a shared camera in split mode.
const $ = (root, selector) => root.querySelector(selector);
const all = (root, selector) => [...root.querySelectorAll(selector)];
const el = (tag, cls, text) => {
    const element = document.createElement(tag);
    element.className = cls;
    if (text) element.textContent = text;
    return element;
};
const svg = tag => document.createElementNS('http://www.w3.org/2000/svg', tag);
const words = name => name.replace(/_/g, ' ').replace(/([a-z0-9])([A-Z])/g, '$1 $2');

function pinColor(kind) {
    if (kind === 'exec') return '#f4f7fc';
    if (/bool/.test(kind)) return '#ed525e';
    if (/real|float|double/.test(kind)) return '#96e763';
    if (/int|byte/.test(kind)) return '#50e6cf';
    if (/name|class/.test(kind)) return '#c792ff';
    if (/string|text/.test(kind)) return '#f381d6';
    if (/struct/.test(kind)) return '#ffcb57';
    return '#50bfff';
}

function nodeStyle(node) {
    const k = node.kind;
    if (k === 'EdGraphNode_Comment' || k === 'Comment') return ['note', 'Note', node.title || 'Comment'];
    if (k === 'MaterialOutput') return ['entry', '◆', 'Material Output'];
    if (k === 'NamedRerouteDeclaration' || k === 'NamedRerouteUsage')
        return ['flow', k === 'NamedRerouteDeclaration' ? 'OUT' : 'IN', node.title || words(k)];
    if (node.details && /Parameter/.test(k)) return ['variable', 'P', node.title || words(k)];
    if (k === 'Tunnel') return ['entry', 'M', node.pins.some(p => p.output) ? 'Inputs' : 'Outputs'];
    if (/Event|Input(Key|Action|Axis)/.test(k)) return ['event', '◆', node.title || words(k)];
    if (/FunctionEntry|FunctionResult|MacroInstance/.test(k)) return ['entry', 'ƒ', node.title || words(k)];
    if (/Variable/.test(k)) return ['variable', k === 'VariableSet' ? 'SET' : 'GET', node.title || words(k)];
    if (k === 'IfThenElse') return ['flow', '⑂', 'Branch'];
    return ['call', 'ƒ', node.title || words(k)];
}

// A thread has exactly one owner. Also expose pin threads at the other
// endpoint of the same wire without copying the thread or following hops.
function discussionIndex(panel, revision, nodes) {
    const threads = new Map();
    function refresh() {
        for (const block of all(panel, '[data-bp-thread][data-side="' + revision + '"]'))
            threads.set(block.dataset.bpThread, block);
    }
    refresh();
    const titles = new Map([[panel.dataset.bpPanel, 'Graph']]);
    const groups = new Map();
    for (const node of nodes) {
        const title = nodeStyle(node)[2];
        const own = [node.key, ...node.properties, ...node.pins.map(p => p.key)];
        const linked = node.pins.flatMap(p => p.links);
        for (const key of own) {
            groups.set(key, {own, linked});
            titles.set(key, title);
        }
        for (const pin of node.pins) titles.set(pin.key, title + ' / ' + pin.name);
        for (const detail of node.details || [])
            titles.set(detail.key, title + ' / ' + detail.name + ' = ' + detail.value);
    }
    function lookup(key) {
        const {own, linked} = groups.get(key) || {own:[key], linked:[]};
        const related = new Set(linked);
        for (const id of own) related.delete(id);
        const blocks = new Map();
        let direct = 0, total = 0;
        for (const id of new Set([key, ...own, ...related])) {
            const block = threads.get(id);
            if (!block) continue;
            const label = $(block, '.bp-anchor');
            label.dataset.label ||= label.textContent;
            const text = related.has(id) ? 'Connected · ' + titles.get(id) : label.dataset.label;
            blocks.set(block, text);
            const count = all(block, ':scope > .comment').length;
            if (!related.has(id)) direct += count;
            total += count;
        }
        return {blocks, direct, total, title:titles.get(key)};
    }
    return {lookup, refresh, has:key => threads.has(key)};
}

function showBadge(head, comments) {
    if (!comments.total) return;
    const badge = $(head, '.bp-badge') || el('span', 'bp-badge');
    badge.classList.toggle('linked', !comments.direct);
    badge.textContent = comments.total;
    badge.title = comments.direct + ' on this node, ' + (comments.total-comments.direct) + ' on connected pins';
    head.setAttribute('aria-label', head.dataset.label + ' · ' + badge.title);
    head.append(badge);
}

function graphView(panel, section, data, side, select) {
    const canvas = $(panel, '.bp-canvas');
    const edits = new Map(all(panel, '[data-edit]').map(e => [e.dataset.edit, e.dataset.state]));
    const discussions = new Map();
    const refresh = new Map();
    const scenes = [];
    const changes = new Map();
    const boxes = [];
    const controls = all(section, '[data-bp-side]');
    const sides = controls.slice(0, 2).map(b => b.dataset.bpSide);
    const active = side === 'both' ? sides : [side];
    canvas.replaceChildren();
    for (const btn of controls) {
        btn.setAttribute('aria-pressed', btn.dataset.bpSide === side);
        btn.disabled = btn.dataset.bpSide !== 'both' && !data[btn.dataset.bpSide];
    }

    for (const revision of active) {
        const frame = el('div', 'bp-frame');
        const label = controls.find(b => b.dataset.bpSide === revision).textContent;
        const world = el('div', 'bp-world');
        const wires = svg('svg');
        world.append(wires);
        frame.dataset.revision = revision;
        frame.append(world);
        canvas.append(frame);
        scenes.push({frame, world});
        const nodes = data[revision];
        const index = discussionIndex(panel, revision, nodes || []);
        const {lookup, has} = index;
        discussions.set(revision, lookup);
        const corner = el(nodes ? 'button' : 'span', 'bp-corner', label);
        if (nodes) {
            corner.type = 'button';
            const showCount = () => {
                const info = lookup(panel.dataset.bpPanel);
                corner.textContent = label + (info.total ? ' · ' + info.total : '');
            };
            showCount();
            refresh.set(revision, () => {
                index.refresh();
                showCount();
                for (const head of all(world, '.bp-title')) showBadge(head, lookup(head.dataset.bpTarget));
                for (const target of all(world, '.bp-pin, .bp-detail'))
                    target.classList.toggle('has-note', has(target.dataset.bpTarget));
            });
            corner.title = 'Discuss graph on ' + label;
            corner.onclick = () => select(revision, panel.dataset.bpPanel);
        }
        frame.append(corner);
        if (!nodes?.length) {
            frame.append(el('div', 'bp-message', nodes ? 'No saved nodes' : 'Graph absent in ' + label));
            continue;
        }
        const sockets = new Map();
        const cards = [];
        const target = (key, title, cls) => {
            const button = el('button', cls);
            button.type = 'button';
            button.dataset.bpTarget = key;
            button.title = title;
            button.setAttribute('aria-label', 'Comment on ' + label + ' · ' + title);
            if (edits.has(key)) button.classList.add(edits.get(key));
            if (has(key)) button.classList.add('has-note');
            button.onclick = () => select(revision, key);
            return button;
        };

        for (const n of [...nodes].sort((a,b) => a.y - b.y || a.x - b.x)) {
            const [style, icon, title] = nodeStyle(n);
            const card = el('div', 'bp-node ' + style);
            const head = target(n.key, title + ' · ' + words(n.kind), 'bp-title');
            head.append(el('b', '', icon), el('span', '', title));
            card.append(head);
            for (const detail of n.details || []) {
                const button = target(detail.key, title + ' · ' + detail.name + ' = ' + detail.value, 'bp-detail');
                button.append(el('span', '', words(detail.name)), el('code', '', detail.compact || detail.value || '“”'));
                card.append(button);
            }
            const columns = el('div', 'bp-pins');
            const left = el('div', 'inputs'), right = el('div', 'outputs');
            columns.append(left, right);
            card.append(columns);
            let modified = edits.has(n.key) || n.properties.some(k => edits.has(k));
            head.dataset.label = head.getAttribute('aria-label');
            showBadge(head, lookup(n.key));
            for (const pin of n.pins) {
                modified ||= edits.has(pin.key);
                const exec = pin.kind === 'exec';
                const pinTitle = pin.name + ' · ' + pin.kind + (pin.default ? ' = ' + pin.default : '');
                const button = target(pin.key, title + ' / ' + pinTitle, 'bp-pin');
                const dot = el('i', (exec ? 'exec ' : '') + (pin.links.length ? 'wired' : ''));
                dot.style.setProperty('--pin', pinColor(pin.kind));
                button.append(dot);
                if (!exec || !['execute', 'then'].includes(pin.name))
                    button.append(el('span', '', words(pin.name) + (/^[RGBA]+$/.test(pin.kind) ? ' · ' + pin.kind : '')));
                if (pin.default && !pin.output && !pin.links.length && pin.name !== 'self')
                    button.append(el('code', '', pin.default));
                (pin.output ? right : left).append(button);
                sockets.set(pin.key, {dot, pin, card});
            }
            card.onclick = e => {
                if (!e.target.closest('button')) select(revision, n.key);
            };
            if (modified) card.classList.add(edits.get(n.key) || 'edited');
            world.append(card);
            cards.push({node:n, card, revision, modified, x:n.x * 1.24, y:n.y * 1.24});
        }
        // Measure the whole graph in one layout pass before positioning the cards.
        for (const box of cards) {
            box.w = box.card.offsetWidth;
            box.h = box.card.offsetHeight;
        }
        const occupied = [];
        for (const box of cards) {
            for (const previous of occupied) {
                if (box.x + box.w + 12 > previous.x && box.x < previous.x + previous.w + 12 &&
                    box.y + box.h + 12 > previous.y)
                    box.y = Math.max(box.y, previous.y + previous.h + 12);
            }
            occupied.push(box);
            boxes.push(box);
            if (box.modified) changes.set(box.node.key, box);
            box.card.style.left = box.x + 'px';
            box.card.style.top = box.y + 'px';
        }
        const origin = world.getBoundingClientRect();
        for (const socket of sockets.values()) {
            const rect = socket.dot.getBoundingClientRect();
            socket.x = rect.left - origin.left + rect.width / 2;
            socket.y = rect.top - origin.top + rect.height / 2;
        }
        for (const {pin, x, y, card} of sockets.values()) {
            if (!pin.output) continue;
            for (const key of pin.links) {
                const end = sockets.get(key);
                if (!end) continue;
                const path = svg('path');
                let route = 'M' + x + ',' + y;
                if (end.x < x && (card.offsetTop > end.card.offsetTop + end.card.offsetHeight ||
                                  end.card.offsetTop > card.offsetTop + card.offsetHeight)) {
                    // Loop around the outside of vertically stacked nodes.
                    const mid = y < end.y ? (card.offsetTop + card.offsetHeight + end.card.offsetTop) / 2
                        : (end.card.offsetTop + end.card.offsetHeight + card.offsetTop) / 2;
                    route += ' h12 q28 0 28 ' + (mid-y)/2 + ' T' + (x+12) + ',' + mid +
                        ' H' + (end.x-12) + ' q-28 0 -28 ' + (end.y-mid)/2 +
                        ' T' + (end.x-12) + ',' + end.y + ' h12';
                } else {
                    const bend = Math.max(24, Math.min(290, Math.abs(end.x - x) * .55));
                    route += ' C' + (x+bend) + ',' + y + ' ' + (end.x-bend) + ',' + end.y + ' ' + end.x + ',' + end.y;
                }
                path.setAttribute('d', route);
                path.setAttribute('stroke', pinColor(pin.kind));
                if (end.pin.kind === 'named link') path.setAttribute('stroke-dasharray', '7 5');
                if (edits.has(pin.key) || edits.has(key)) path.classList.add('changed');
                wires.append(path);
            }
        }
    }

    let scale = 1, cx = 0, cy = 0, index = -1;
    const modified = [...changes.values()];
    $(section, '[data-bp-action="change"]').disabled = !modified.length;
    function draw() {
        for (const {frame, world} of scenes) {
            const x = frame.clientWidth / 2 - cx * scale, y = frame.clientHeight / 2 - cy * scale;
            world.style.transform = 'translate(' + x + 'px,' + y + 'px) scale(' + scale + ')';
            world.style.setProperty('--badge-scale', Math.max(1, Math.min(3, 1/scale)));
            frame.style.backgroundPosition = x + 'px ' + y + 'px';
            const grid = (scale < .55 ? 80 : 32) * scale + 'px';
            frame.style.backgroundSize = grid + ' ' + grid;
        }
    }
    function focus(box) {
        if (!box) return;
        index = modified.indexOf(box);
        boxes.forEach(b => b.card.classList.toggle('focused', b.node.key === box.node.key));
        // A renamed parameter can make one card wider than its counterpart.
        // Frame both when they overlap, without zooming out across distant moves.
        let left = box.x, right = box.x + box.w, top = box.y, bottom = box.y + box.h;
        const peer = boxes.find(b => b.node.key === box.node.key && b.revision !== box.revision);
        if (peer && peer.x < right && peer.x + peer.w > left && peer.y < bottom && peer.y + peer.h > top) {
            left = Math.min(left, peer.x);
            right = Math.max(right, peer.x + peer.w);
            top = Math.min(top, peer.y);
            bottom = Math.max(bottom, peer.y + peer.h);
        }
        cx = (left + right) / 2;
        cy = (top + bottom) / 2;
        scale = Math.min(1.05, scenes[0].frame.clientWidth / (right - left + 90), canvas.clientHeight / (bottom - top + 60));
        draw();
    }
    function fit(initial = false) {
        if (!boxes.length || !canvas.clientWidth) return;
        boxes.forEach(b => b.card.classList.remove('focused'));
        index = -1;
        const x = Math.min(...boxes.map(b => b.x)), y = Math.min(...boxes.map(b => b.y));
        const w = Math.max(...boxes.map(b => b.x + b.w)) - x;
        const h = Math.max(...boxes.map(b => b.y + b.h)) - y;
        scale = Math.min(1.15, (scenes[0].frame.clientWidth - 48) / w, (canvas.clientHeight - 80) / h);
        cx = x + w / 2;
        cy = y + h / 2;
        if (initial && (scale < .20 || (scale < .4 && modified.length && modified[0].node.details)))
            focus(modified[0] || boxes[0]);
        else draw();
    }
    function zoom(factor, x=0, y=0) {
        const next = Math.max(.02, Math.min(2.5, scale * factor));
        cx += x * (1/scale - 1/next);
        cy += y * (1/scale - 1/next);
        scale = next;
        draw();
    }
    let drag;
    canvas.onpointerdown = e => {
        if (e.target.closest('button, .bp-node') || e.button !== 0) return;
        canvas.setPointerCapture(e.pointerId);
        drag = [e.clientX, e.clientY, cx, cy];
    };
    canvas.onpointermove = e => {
        if (!drag) return;
        cx = drag[2] - (e.clientX - drag[0]) / scale;
        cy = drag[3] - (e.clientY - drag[1]) / scale;
        draw();
    };
    canvas.onlostpointercapture = () => { drag = null; };
    canvas.onwheel = e => {
        e.preventDefault();
        const r = e.target.closest('.bp-frame').getBoundingClientRect();
        zoom(Math.exp(-Math.sign(e.deltaY) * .16), e.clientX-r.left-r.width/2, e.clientY-r.top-r.height/2);
    };
    canvas.onkeydown = e => {
        if (!e.key.startsWith('Arrow')) return;
        e.preventDefault();
        cx += (e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0) * 70 / scale;
        cy += (e.key === 'ArrowDown' ? 1 : e.key === 'ArrowUp' ? -1 : 0) * 70 / scale;
        draw();
    };
    fit(true);
    return {
        fit, in: () => zoom(1.25), out: () => zoom(.8),
        change: () => focus(modified[++index % modified.length]),
        discussions, refresh,
        locate(revision, key) {
            focus(boxes.find(b => b.revision === revision && (b.node.key === key || b.node.properties.includes(key) ||
                b.node.pins.some(pin => pin.key === key))));
        }
    };
}

function init(root) {
    let section, panel, graph, side, restore, syncDock;
    const drafts = new Map();
    const sections = all(root, '[data-bp-section]');
    const tabs = all(root, '[data-section]');
    const comment = location.hash ? document.getElementById(location.hash.slice(1)) : null;
    const target = comment && root.contains(comment) && comment.closest('[data-bp-thread], .asset-row');
    const activate = (group, item, revision) => {
        restore?.();
        section = group;
        for (const s of sections) s.hidden = s !== section;
        for (const tab of tabs) tab.setAttribute('aria-pressed', tab.dataset.section === section.dataset.bpSection);
        const picker = $(section, '[data-graph-picker]');
        if (picker && item) picker.value = item.dataset.bpPanel;
        panel = item || $(section, '[data-bp-panel]');
        graph = null;
        if (!picker) {
            root.classList.remove('bp-wide');
            return;
        }
        for (const node of all(section, '[data-bp-panel]')) node.hidden = node !== panel;
        const data = JSON.parse($(panel, '[data-graph-data]').textContent);
        side = data[revision] ? revision : 'both';
        graph = graphView(panel, section, data, side, select);
        $(section, '[data-bp-action="wide"]').textContent = root.classList.contains('bp-wide') ? 'Exit' : 'Expand';
    };
    function select(revision, key) {
        restore?.();
        const lookup = graph.discussions.get(revision);
        const store = $(panel, '[data-bp-store]');
        const dock = $(panel, '[data-bp-dock]');
        const inspector = dock.closest('.bp-inspector');
        inspector.hidden = false;
        const label = $(section, '[data-bp-side="' + revision + '"]').textContent + ' · ' + lookup(key).title;
        $(inspector, 'header strong').textContent = label;
        // The composer returns focus to its original button on cancel.
        const draftKey = revision + ':' + key;
        const {button, slot} = drafts.get(draftKey) || {
            button: el('button', 'bp-add', '+ Comment'),
            slot: el('div', 'bp-draft')
        };
        button.type = 'button';
        button.setAttribute('aria-label', 'Comment on ' + label);
        Object.assign(button.dataset, {compose:'comment', side:revision, assetKey:key});
        slot.dataset.composerSlot = '';
        dock.append(button, slot);
        let blocks;
        syncDock = () => {
            blocks = lookup(key).blocks;
            for (const [block, anchor] of blocks) {
                $(block, '.bp-anchor').textContent = anchor;
                if (block.parentElement !== dock) button.before(block);
            }
        };
        syncDock();
        if (!drafts.has(draftKey)) {
            const owner = panel;
            slot.addEventListener('bp-post', ({detail}) => {
                let block = $(owner, '[data-bp-thread="' + key + '"][data-side="' + revision + '"]');
                if (!block) {
                    block = el('div', '');
                    Object.assign(block.dataset, {bpThread:key, side:revision});
                    block.append(el('div', 'bp-anchor', detail.label));
                    store.append(block);
                }
                block.append(detail.saved);
                drafts.delete(draftKey);
                if (owner === panel && graph) {
                    graph.refresh.get(revision)?.();
                    syncDock?.();
                }
            });
        }
        const marks = all(panel, '[data-revision="' + revision + '"] [data-bp-target="' + key + '"]');
        marks.forEach(b => b.classList.add('selected'));
        restore = () => {
            if (slot.childElementCount) drafts.set(draftKey, {button, slot});
            else drafts.delete(draftKey);
            store.append(...blocks.keys());
            dock.replaceChildren();
            inspector.hidden = true;
            marks.forEach(b => b.classList.remove('selected'));
            restore = null;
            syncDock = null;
        };
        graph.locate(revision, key);
        inspector.scrollTop = 0;
        if (!blocks.size) button.click();
        inspector.closest('.bp-workspace').scrollIntoView({block:'nearest'});
    }
    function expand() {
        const wide = root.classList.toggle('bp-wide');
        $(section, '[data-bp-action="wide"]').textContent = wide ? 'Exit' : 'Expand';
        graph.fit(true);
    }
    root.addEventListener('keydown', e => {
        if (e.key === 'Escape' && root.classList.contains('bp-wide')) expand();
    });
    root.addEventListener('click', e => {
        const button = e.target.closest('button');
        if (!button) return;
        const {section: id, bpSide, bpAction} = button.dataset;
        if (button.hasAttribute('data-bp-close')) {
            restore?.();
            graph.fit(true);
            $(panel, '.bp-canvas').focus({preventScroll:true});
        }
        if (id) {
            const group = sections.find(s => s.dataset.bpSection === id);
            activate(group, $(group, '[data-bp-panel]:not([hidden])'), side);
        }
        if (bpSide) activate(section, panel, bpSide);
        if (bpAction === 'wide') expand();
        else if (bpAction) graph[bpAction]();
    });
    root.addEventListener('change', e => {
        if (e.target.matches('[data-graph-picker]'))
            activate(section, $(section, '[data-bp-panel="' + e.target.value + '"]'), side);
    });
    if (target) {
        activate(target.closest('[data-bp-section]'), target.closest('[data-bp-panel]'));
        if (graph) select(target.dataset.side, target.dataset.bpThread);
        comment.scrollIntoView({block:'nearest'});
    } else {
        activate(sections.find(s => !s.hidden));
    }
    let width = root.clientWidth;
    new ResizeObserver(() => {
        if (width !== root.clientWidth && root.clientWidth) graph?.fit(true);
        width = root.clientWidth;
    }).observe(root);
}

export function initBlueprints(scope) {
    all(scope, '[data-blueprint]').forEach(init);
}
