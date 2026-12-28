// Redirect old language URLs and retain the selected section.
const legacyUrl = new URL(window.location.href);
const legacyLang = legacyUrl.searchParams.get('lang')?.toLowerCase();
const pages = {en: 'en.html', ru: legacyUrl.protocol === 'file:' ? 'index.html' : './'};
if (legacyLang === 'en' || legacyLang === 'ru') {
  legacyUrl.searchParams.delete('lang');
  const target = new URL(pages[legacyLang], legacyUrl);
  target.search = legacyUrl.search;
  target.hash = legacyUrl.hash;
  window.location.replace(target.href);
}

for (const link of document.querySelectorAll('.lang-switch a')) {
  link.href = pages[link.hreflang];
  link.addEventListener('click', () => { link.hash = window.location.hash; });
}

const navigation = document.getElementById('navigation');
const menu = document.querySelector('.menu');
const navLinks = [...navigation.querySelectorAll('a')];
const mast = document.querySelector('.mast');

/** Синхронизирует мобильное меню и состояние кнопки для экранного диктора. */
function setMenu(open) {
  navigation.classList.toggle('visible', open);
  menu.setAttribute('aria-expanded', String(open));
}
menu.addEventListener('click', event => {
  const opening = !navigation.classList.contains('visible');
  setMenu(opening);
  if (opening && event.detail === 0) navLinks[0].focus();
});
document.addEventListener('click', event => {
  if (!menu.contains(event.target)) setMenu(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && navigation.classList.contains('visible')) {
    setMenu(false);
    menu.focus();
  }
});
mast.addEventListener('focusout', event => {
  if (!mast.contains(event.relatedTarget)) setMenu(false);
});

/** Отмечает раздел под закреплённой шапкой. Измеряем после изменения высоты раскрытых блоков. */
function markSection() {
  const edge = mast.offsetHeight + 36;
  const active = navLinks.filter(link => document.querySelector(link.hash).getBoundingClientRect().top <= edge).pop();
  for (const link of navLinks) {
    if (link === active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
}
window.addEventListener('scroll', markSection, {passive: true});
window.addEventListener('resize', markSection);
document.addEventListener('toggle', markSection, true);
markSection();

/**
 * Кнопка выбирает только панель своей группы через aria-controls.
 * Вложенные переключатели сохраняют выбор при смене основной задачи.
 * Узкий экран показывает то же описание под общей группой кнопок.
 */
function selectView(button) {
  const group = button.closest('[data-switch]');
  for (const item of group.querySelectorAll('button')) {
    const selected = item === button;
    item.setAttribute('aria-pressed', String(selected));
    document.getElementById(item.getAttribute('aria-controls')).hidden = !selected;
  }
  if (group.classList.contains('use-cases')) {
    document.querySelector('.case-text').textContent = button.querySelector('small').textContent;
    document.getElementById('demo-path').textContent = button.querySelector('span').textContent;
  }
}
for (const button of document.querySelectorAll('[data-switch] button')) {
  button.addEventListener('click', () => selectView(button));
}

const query = document.getElementById('query');
const hits = document.querySelectorAll('#hits li');
/** Поиск по подстроке только в пяти учебных записях. Пустая строка возвращает весь набор. */
function filterSample() {
  const phrase = query.value.trim().toLowerCase();
  let count = 0;
  for (const hit of hits) {
    hit.hidden = !hit.textContent.toLowerCase().includes(phrase);
    if (!hit.hidden) count++;
  }
  document.querySelector('#find .empty').hidden = count > 0;
}
query.addEventListener('input', filterSample);
for (const example of document.querySelectorAll('.queries button')) {
  example.addEventListener('click', () => {
    query.value = example.textContent;
    filterSample();
  });
}

const timeline = document.querySelector('.roadmap-body');
/** Переключает хронологию и предложения целиком, сохраняя раскрытые описания. */
function filterRoadmap(value) {
  for (const button of document.querySelectorAll('#filter button')) {
    button.setAttribute('aria-pressed', String(button.dataset.filter === value));
  }
  for (const item of timeline.children) {
    item.hidden = value !== 'all' && item.dataset.stage !== value;
  }
}
for (const button of document.querySelectorAll('#filter button')) {
  button.addEventListener('click', () => {
    // Если фильтр на закреплённой панели сократил длинный список, покажем его начало.
    const scrolled = timeline.getBoundingClientRect().top < mast.offsetHeight;
    filterRoadmap(button.dataset.filter);
    if (scrolled) document.getElementById('roadmap').scrollIntoView({behavior: 'instant'});
  });
}

/** Содержимое берётся из локального шаблона. Нативный dialog управляет фокусом и Escape. */
const dialog = document.querySelector('dialog');
const body = dialog.querySelector('.dialog-body');
let activeDialogId = null;
function renderDialog(id) {
  const template = document.getElementById(id);
  if (!template) return;
  activeDialogId = id;
  body.replaceChildren(template.content.cloneNode(true));
  const h2 = body.querySelector('h2');
  if (h2) h2.id = 'info-title';
}
for (const opener of document.querySelectorAll('[data-dialog]')) {
  opener.addEventListener('click', () => {
    renderDialog(opener.dataset.dialog);
    dialog.showModal();
    dialog.scrollTop = 0;
  });
}
dialog.querySelector('.dismiss').addEventListener('click', () => dialog.close());
dialog.addEventListener('close', () => { activeDialogId = null; });
dialog.addEventListener('click', event => {
  const link = event.target.closest('a');
  if (link) {
    dialog.close();
    if (link.dataset.show) selectView(document.querySelector('.case[aria-controls="' + link.dataset.show + '"]'));
    if (link.hash === '#current') {
      filterRoadmap('all');
      document.querySelector('#current details').open = true;
    }
  } else if (event.target === dialog) {
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
  }
});

filterSample();
