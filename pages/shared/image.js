import {markEditor, maybeRefresh, wireFeedback} from './common.js';

for (const mount of document.querySelectorAll('[data-feedback]')) {
  const {run, scan, mark, starred} = JSON.parse(mount.dataset.feedback);
  mount.innerHTML = markEditor(run, scan, mark, starred);
  wireFeedback(mount, (path, saved) => {
    const detail = mount.closest('details');
    if (path === '/marks') detail.querySelector('[data-marked]').textContent =
      saved.note || saved.should_pull != null ? ' · Marked' : '';
    if (path === '/books/stars') detail.querySelector('[data-starred]').textContent = saved.starred ? ' · Starred' : '';
  });
}
if (document.querySelector('#busy-run')) maybeRefresh();
