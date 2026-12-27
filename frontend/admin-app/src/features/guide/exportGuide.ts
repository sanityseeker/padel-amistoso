import { downloadHtml } from '../../admin/tournament/exportReport';
import { currentLanguage, t as tx } from '../../i18n';
import {
  GUIDE,
  MORE_STORIES,
  STORIES,
  guideUrl,
  othersLabel,
  parts,
  shotUrl,
  text,
  type Role,
  type Text,
  type Stage,
  type Step,
} from './guide';

const esc = (value: string) =>
  value.replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]!,
  );

const line = (value: Text) =>
  parts(value)
    .map((p) => (p.label ? `<strong>${esc(p.text)}</strong>` : esc(p.text)))
    .join('');

async function inline(url: string): Promise<string> {
  const response = await fetch(url);
  if (!response.ok) throw new Error(tx('Could not load a screenshot. Try again.'));
  const blob = await response.blob();
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

async function steps(list: Step[]) {
  const items = await Promise.all(
    list.map(async (step) => {
      const url = step.shot && shotUrl(step.shot);
      const image = url ? `<img src="${await inline(url)}" alt="">` : '';
      const note = step.note ? `<p class="note">${line(step.note)}</p>` : '';
      return `<li>${line(step.text)}${note}${image}</li>`;
    }),
  );
  return `<ol>${items.join('')}</ol>`;
}

async function chapter(role: Role, stage: Stage, index: number) {
  const questions = stage.questions
    .map(({ q, a }) => `<dt>${line(q)}</dt><dd>${line(a)}</dd>`)
    .join('');
  return (
    `<h3>${index + 1}. ${esc(text(stage.title))}</h3><p>${line(stage.goal)}</p>` +
    (await steps(stage.steps)) +
    `<p class="box"><strong>${esc(othersLabel(role))}</strong><br>${line(stage.others)}</p>` +
    `<p class="box"><strong>${esc(tx('It worked if'))}</strong><br>${line(stage.done)}</p>` +
    `<h4>${esc(tx('Questions at this stage'))}</h4><dl>${questions}</dl>`
  );
}

const STYLE = `
body{font:16px/1.5 system-ui,sans-serif;color:#111;background:#fff;max-width:46rem;margin:0 auto;padding:1rem}
h2{margin-top:2.5rem;border-bottom:1px solid #ccc;padding-bottom:.25rem}
li{margin-bottom:1rem}
.note{margin:.25rem 0;color:#555;font-size:.9rem}
img{display:block;max-width:100%;border:1px solid #ccc;border-radius:8px;margin-top:.5rem}
.players img{max-width:18rem}
.box{border-left:4px solid #1c5fa8;background:#f1f5fa;padding:.5rem .75rem}
dt{font-weight:600}
dd{margin:0 0 .75rem}
@media print{li,img{break-inside:avoid}h2{break-after:avoid}.players img{max-width:12rem}}
`;

/** Saves one role as a single HTML file with the pictures inside, to send or to print. */
export async function downloadRunbook(role: Role) {
  const title = role === 'players' ? tx('Guide for players') : tx('Guide for organizers');
  const stories = await Promise.all(
    [STORIES[role], ...MORE_STORIES[role].map((name) => STORIES[name]!)].map(
      async (story) =>
        `<h2>${esc(text(story.title))}</h2><p>${line(story.intro)}</p>${(
          await Promise.all(story.stages.map((stage, i) => chapter(role, stage, i)))
        ).join('')}`,
    ),
  );
  const tasks = await Promise.all(
    GUIDE[role].map(
      async (task) =>
        `<h2>${esc(text(task.title))}</h2><p>${line(task.summary)}</p>${await steps(task.steps)}`,
    ),
  );
  const link = guideUrl(role);
  downloadHtml(
    `amistoso-${role}-${currentLanguage()}.html`,
    `<!doctype html><html lang="${currentLanguage()}"><head><meta charset="utf-8">` +
      `<meta name="viewport" content="width=device-width,initial-scale=1"><title>${esc(title)}</title>` +
      `<style>${STYLE}</style></head><body class="${role}"><h1>${esc(title)}</h1>` +
      `<p><a href="${esc(link)}">${esc(link)}</a></p>${stories.join('')}${tasks.join('')}</body></html>`,
  );
}
