import {markEditor, maybeRefresh, wireFeedback} from './common.js';

for (const mount of document.querySelectorAll('[data-feedback]')) {
  const {run, scan, mark, starred} = JSON.parse(mount.dataset.feedback);
  mount.innerHTML = markEditor(run, scan, mark, starred);
  wireFeedback(mount);
}
if (document.querySelector('#busy-run')) maybeRefresh();
