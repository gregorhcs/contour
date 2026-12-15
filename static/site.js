const dialog = document.querySelector('#comment-dialog');
document.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-comment')) {
        const {side, line} = button.dataset;
        dialog.querySelector('[name=side]').value = side;
        dialog.querySelector('[name=line]').value = line;
        dialog.querySelector('textarea').value = '';
        const snapshot = side === '0' ? 'Base' : 'Revision ' + side;
        dialog.querySelector('h2').textContent =
            (line ? 'Comment on line ' + line : 'Add file comment') + ' · ' + snapshot;
        dialog.showModal();
        dialog.querySelector('textarea').focus();
    }
    if (button.hasAttribute('data-close')) dialog.close();
});
