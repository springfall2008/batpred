import{_t as e,vt as t,xt as n}from"./predbat_ui.js";import{n as r,t as i}from"./predbat_ui_configGroups.js";var a=n(t(),1),o=e(),s=`
  :root { color-scheme: light; }
  body {
    --apps-bg: #f5f7fa;
    --apps-surface: #fff;
    --apps-border: #dfe3ea;
    --apps-text: #172033;
    --apps-muted: #667085;
    height: auto !important;
    margin: 0 !important;
    padding: .75rem !important;
    border: 0 !important;
    background: var(--apps-bg) !important;
    color: var(--apps-text) !important;
  }
  body.dark-mode {
    --apps-bg: #111827;
    --apps-surface: #1f2937;
    --apps-border: #374151;
    --apps-text: #f3f4f6;
    --apps-muted: #aeb6c5;
    color-scheme: dark;
  }
  .apps-guide {
    margin: .75rem 0;
    padding: .8rem 1rem;
    border: 1px solid #90b8ed;
    border-left: 4px solid #3b82f6;
    border-radius: 8px;
    background: color-mix(in srgb, #3b82f6 8%, var(--apps-surface));
    color: var(--apps-text);
    font-size: .8rem;
    line-height: 1.45;
  }
  .apps-guide strong { display: block; margin-bottom: .15rem; }
  .apps-section-nav {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: .4rem;
    margin: .75rem 0;
    padding: .65rem .75rem;
    border: 1px solid var(--apps-border);
    border-radius: 8px;
    background: var(--apps-surface);
  }
  .apps-section-nav strong {
    margin-right: .25rem;
    color: var(--apps-muted);
    font-size: .68rem;
    letter-spacing: .04em;
    text-transform: uppercase;
  }
  .apps-section-nav a {
    padding: .32rem .48rem;
    border: 1px solid var(--apps-border);
    border-radius: 5px;
    background: var(--apps-bg);
    color: var(--apps-text);
    font-size: .7rem;
    font-weight: 650;
    text-decoration: none;
  }
  .apps-section-nav a:hover,
  .apps-section-nav a:focus-visible {
    border-color: #3b82f6;
    color: #2563eb;
    outline: none;
  }
  .save-controls { display: none !important; }
  table.apps-settings-table {
    width: 100%;
    min-width: 760px;
    border: 1px solid var(--apps-border);
    border-spacing: 0;
    border-radius: 10px;
    overflow: hidden;
    background: var(--apps-surface);
    color: var(--apps-text);
    font-size: .76rem;
    table-layout: fixed;
  }
  table.apps-settings-table > thead > tr > th {
    position: sticky;
    top: 0;
    z-index: 20;
    padding: .7rem .75rem;
    border-bottom: 1px solid var(--apps-border);
    background: var(--apps-surface) !important;
    color: var(--apps-muted);
    text-align: left;
    font-size: .64rem;
    text-transform: uppercase;
    letter-spacing: .04em;
  }
  table.apps-settings-table > thead > tr > th:nth-child(1) { width: 22%; }
  table.apps-settings-table > thead > tr > th:nth-child(2) { width: 36%; }
  table.apps-settings-table > thead > tr > th:nth-child(3) { width: 30%; }
  table.apps-settings-table > thead > tr > th:nth-child(4) { width: 12%; }
  table.apps-settings-table td table {
    width: 100%;
    min-width: 0;
    border: 0;
    border-collapse: collapse;
    background: transparent;
  }
  table.apps-settings-table td table td {
    padding: .25rem;
    border: 0;
    background: transparent;
  }
  table.apps-settings-table td table td:last-child,
  table.apps-settings-table td table button {
    width: auto;
    white-space: nowrap;
  }

  /* Nested collections use the same columns at every depth, never a shrinking table. */
  table.apps-settings-table td table { table-layout: fixed; }
  table.apps-settings-table td table > tbody { display: grid; gap: .4rem; }
  table.apps-settings-table td table > tbody > tr {
    display: grid;
    grid-template-columns: minmax(8rem, 1fr) minmax(0, 2fr) 8.5rem;
    align-items: start;
    border-bottom: 1px solid var(--apps-border);
  }
  table.apps-settings-table td table > tbody > tr > td { min-width: 0; padding: .5rem; }
  table.apps-settings-table td table > tbody > tr > td:last-child {
    display: flex; justify-content: flex-end; gap: .3rem; flex-wrap: wrap;
  }
  table.apps-settings-table td table button { margin: 0; }
  table.apps-settings-table tr[data-nested-path$="]"] > td:first-child {
    font-size: 0;
  }
  table.apps-settings-table tr[data-nested-path$="]"] > td:first-child::after {
    content: 'Item ' counter(list-item);
    font-size: .75rem; color: var(--apps-muted); font-weight: 600;
  }
  table.apps-settings-table td table > tbody { counter-reset: list-item; }
  table.apps-settings-table tr[data-nested-path$="]"] { counter-increment: list-item; }
  table.apps-settings-table td table > tbody > tr:has(> td:nth-child(2) > table) > td:nth-child(2) {
    grid-column: 1 / -1; grid-row: 2;
    padding: .5rem .75rem .75rem;
    border: 1px solid var(--apps-border); border-radius: 6px;
    background: color-mix(in srgb, var(--apps-surface) 75%, transparent);
  }
  table.apps-settings-table td table > tbody > tr:has(> td:nth-child(2) > table) > td:last-child {
    grid-column: 3; grid-row: 1;
  }
  table.apps-settings-table td table > tbody > tr[id^="add_anchor_"] {
    display: flex; justify-content: flex-end; border: 0;
  }
  table.apps-settings-table td table > tbody > tr[id^="add_anchor_"] > td:not(:last-child) { display: none; }
  table.apps-settings-table > tbody > tr:has(> td:nth-child(2) > table) {
    display: grid; grid-template-columns: 1fr;
  }
  table.apps-settings-table > tbody > tr:has(> td:nth-child(2) > table) > td:nth-child(2) {
    padding: .75rem;
  }
  table.apps-settings-table > tbody > tr:has(> td:nth-child(2) > table) > td:last-child:empty { display: none; }
  table.apps-settings-table > tbody > tr:has(> td:nth-child(2) > table) > .apps-description {
    grid-row: 2; padding-top: 0;
  }
  /* Keep collection rows spanning the outer four-column table. */
  table.apps-settings-table > tbody { display: block; }
  table.apps-settings-table > thead { display: table; width: 100%; table-layout: fixed; }
  table.apps-settings-table > tbody > tr:not(:has(> td:nth-child(2) > table)) {
    display: table; width: 100%; table-layout: fixed;
  }
  table.apps-settings-table > tbody > tr[data-arg-name]:not(:has(> td:nth-child(2) > table)) > td:nth-child(1) { width: 22%; }
  table.apps-settings-table > tbody > tr[data-arg-name]:not(:has(> td:nth-child(2) > table)) > td:nth-child(2) { width: 36%; }
  table.apps-settings-table > tbody > tr[data-arg-name]:not(:has(> td:nth-child(2) > table)) > td:nth-child(3) { width: 30%; }
  table.apps-settings-table > tbody > tr[data-arg-name]:not(:has(> td:nth-child(2) > table)) > td:nth-child(4) { width: 12%; }
  .apps-comparison-row > td:nth-child(2) > table > tbody > tr[data-nested-path] {
    padding: .75rem; border: 1px solid var(--apps-border); border-radius: 8px;
    background: var(--apps-surface);
  }
  table.apps-settings-table .apps-comparison-row > td:nth-child(2) > table > tbody > tr > td:first-child::after {
    content: 'Comparison ' counter(list-item);
  }
  .apps-comparison-row {
    --group-colour: #e76f51;
    margin-bottom: .75rem;
    border: 1px solid color-mix(in srgb, var(--group-colour) 32%, var(--apps-border));
    border-left: 5px solid var(--group-colour);
    border-radius: 10px;
    background: color-mix(in srgb, var(--group-colour) 4%, var(--apps-surface));
    overflow: hidden;
  }
  table.apps-settings-table > tbody > .apps-comparison-row > td:first-child,
  table.apps-settings-table > tbody > .apps-comparison-row > .apps-description,
  table.apps-settings-table > tbody > .apps-comparison-row > td:last-child:empty {
    display: none;
  }
  table.apps-settings-table > tbody > .apps-comparison-row > td:nth-child(2) {
    padding: 0 !important;
  }
  .apps-comparison-intro {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 1rem;
    padding: .9rem 1rem;
    border-bottom: 1px solid color-mix(in srgb, var(--group-colour) 28%, var(--apps-border));
    background: color-mix(in srgb, var(--group-colour) 11%, var(--apps-surface));
  }
  .apps-comparison-intro h3,
  .apps-comparison-intro p { margin: 0; }
  .apps-comparison-intro h3 { font-size: .92rem; }
  .apps-comparison-intro p { margin-top: .2rem; color: var(--apps-muted); font-size: .74rem; }
  .apps-comparison-count {
    flex: 0 0 auto;
    padding: .28rem .5rem;
    border: 1px solid color-mix(in srgb, var(--group-colour) 35%, var(--apps-border));
    border-radius: 999px;
    background: var(--apps-surface);
    color: var(--apps-muted);
    font-size: .68rem;
    font-weight: 700;
    white-space: nowrap;
  }
  .apps-comparison-row > td:nth-child(2) > table { padding: .85rem; }
  .apps-comparison-row > td:nth-child(2) > table > tbody { gap: .85rem; }
  table.apps-settings-table .apps-comparison-card {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    padding: 0;
    border: 1px solid color-mix(in srgb, var(--group-colour) 34%, var(--apps-border));
    border-left: 4px solid var(--group-colour);
    border-radius: 9px;
    background: var(--apps-surface);
    box-shadow: 0 2px 7px rgb(15 23 42 / .06);
    overflow: hidden;
  }
  table.apps-settings-table .apps-comparison-card > td:first-child {
    display: flex;
    align-items: center;
    min-height: 2.6rem;
    padding: .65rem .8rem;
    background: color-mix(in srgb, var(--group-colour) 8%, var(--apps-surface));
  }
  table.apps-settings-table .apps-comparison-card > td:first-child::after {
    content: attr(data-item-label);
    color: var(--apps-text);
    font-size: .78rem;
    letter-spacing: .02em;
    text-transform: uppercase;
  }
  table.apps-settings-table .apps-comparison-card > td:nth-child(2) {
    grid-column: 1 / -1;
    grid-row: 2;
    margin: 0;
    padding: .35rem .75rem .75rem;
    border: 0;
    border-top: 1px solid var(--apps-border);
    border-radius: 0;
    background: var(--apps-surface);
  }
  table.apps-settings-table .apps-comparison-card > td:last-child {
    grid-column: 2;
    grid-row: 1;
    align-items: center;
    padding: .45rem .7rem;
    background: color-mix(in srgb, var(--group-colour) 8%, var(--apps-surface));
  }
  table.apps-settings-table .apps-comparison-card > td:nth-child(2) > table > tbody {
    gap: 0;
  }
  table.apps-settings-table .apps-comparison-card > td:nth-child(2) > table > tbody > tr {
    grid-template-columns: minmax(8rem, 1fr) minmax(0, 2fr) 8.5rem;
  }
  table.apps-settings-table .apps-rate-group {
    margin: .55rem 0;
    border: 1px solid var(--apps-border);
    border-radius: 8px;
    background: color-mix(in srgb, var(--group-colour) 3%, var(--apps-surface));
    overflow: hidden;
  }
  table.apps-settings-table .apps-rate-group > td:first-child {
    display: flex;
    align-items: center;
    padding: .6rem .7rem;
    background: color-mix(in srgb, var(--group-colour) 7%, var(--apps-surface));
    font-size: 0;
  }
  table.apps-settings-table .apps-rate-group > td:first-child::after {
    content: attr(data-item-label);
    color: var(--apps-text);
    font-size: .75rem;
    font-weight: 700;
  }
  table.apps-settings-table .apps-rate-group > td:nth-child(2) {
    margin: 0;
    padding: .45rem .65rem .65rem;
    border: 0;
    border-top: 1px solid var(--apps-border);
    border-radius: 0;
  }
  table.apps-settings-table .apps-rate-period {
    grid-template-columns: minmax(6rem, .7fr) minmax(0, 2fr) 8.5rem;
    margin-top: .35rem;
    border: 1px solid color-mix(in srgb, var(--apps-border) 85%, transparent);
    border-radius: 6px;
    background: var(--apps-surface);
  }
  table.apps-settings-table .apps-rate-period > td:first-child {
    font-size: 0;
  }
  table.apps-settings-table .apps-rate-period > td:first-child::after {
    content: attr(data-item-label);
    color: var(--apps-muted);
    font-size: .7rem;
    font-weight: 700;
  }
  tr[data-apps-group] { --group-colour: #64748b; }
  tr[data-apps-group="system"] { --group-colour: #3b82f6; }
  tr[data-apps-group="solar"] { --group-colour: #d99a00; }
  tr[data-apps-group="load"] { --group-colour: #0f9f8f; }
  tr[data-apps-group="battery"] { --group-colour: #17a864; }
  tr[data-apps-group="plan"] { --group-colour: #a855f7; }
  tr[data-apps-group="inverter"] { --group-colour: #6366f1; }
  tr[data-apps-group="car"] { --group-colour: #168aad; }
  tr[data-apps-group="tariffs"] { --group-colour: #e76f51; }
  tr[data-apps-group="heating"] { --group-colour: #ef4444; }
  tr[data-apps-group="iboost"] { --group-colour: #f97316; }
  tr[data-apps-group] > td {
    padding: .65rem .75rem;
    border: 0;
    border-bottom: 1px solid color-mix(in srgb, var(--apps-border) 70%, transparent);
    background: color-mix(in srgb, var(--group-colour) 5%, var(--apps-surface));
    color: var(--apps-text);
    vertical-align: middle;
    overflow-wrap: anywhere;
  }
  tr[data-apps-group] > td:first-child {
    border-left: 4px solid var(--group-colour);
    font-weight: 700;
  }
  tr[data-apps-group]:hover > td { background: color-mix(in srgb, var(--group-colour) 10%, var(--apps-surface)); }
  .apps-group-row {
    display: table;
    width: 100%;
    margin-top: .8rem;
    table-layout: fixed;
  }
  .apps-group-row th {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: .8rem .85rem;
    border-top: 1px solid color-mix(in srgb, var(--group-colour) 34%, var(--apps-border));
    border-bottom: 1px solid color-mix(in srgb, var(--group-colour) 34%, var(--apps-border));
    border-left: 5px solid var(--group-colour);
    background: color-mix(in srgb, var(--group-colour) 17%, var(--apps-surface));
    color: var(--apps-text);
    text-align: left;
    font-size: .75rem;
    text-transform: uppercase;
    letter-spacing: .055em;
  }
  .apps-group-row th::after {
    content: attr(data-item-count);
    color: var(--apps-muted);
    font-size: .65rem;
    font-weight: 600;
    letter-spacing: 0;
    text-transform: none;
  }
  .apps-group-row:first-child { margin-top: 0; }
  .apps-group-row:first-child th { border-top: 0; }
  .apps-group-row[id] { scroll-margin-top: 3.25rem; }
  .apps-comparison-heading {
    margin-top: 1.35rem;
  }
  .apps-comparison-heading th {
    border-color: color-mix(in srgb, #e76f51 40%, var(--apps-border));
    border-left-color: #e76f51;
    background: color-mix(in srgb, #e76f51 20%, var(--apps-surface));
  }
  .apps-description { color: var(--apps-muted) !important; line-height: 1.4; font-weight: 400; }
  .edit-input, .apps-choice-input {
    width: min(100%, 28rem) !important;
    box-sizing: border-box;
    padding: .45rem .55rem !important;
    border: 1px solid var(--apps-border) !important;
    border-radius: 5px !important;
    background: var(--apps-surface) !important;
    color: var(--apps-text) !important;
  }
  .edit-button, .save-button, .cancel-button, .save-all-button, .discard-all-button { border-radius: 5px !important; }
  .row-changed > td { background: color-mix(in srgb, #fbbf24 16%, var(--apps-surface)) !important; }
  @media (max-width: 700px) {
    body { padding: .5rem !important; overflow-x: auto; }
    .apps-guide { min-width: 700px; }
  }
`;function c(){let e=(0,a.useRef)(null),[t,n]=(0,a.useState)({text:`No unsaved changes`,saveDisabled:!0,discardDisabled:!0}),c=(0,a.useRef)(null),l=(0,a.useRef)({});function u(){let t=e.current?.contentDocument;if(!t)return;t.querySelector(`.menu-bar`)?.remove();let a=document.documentElement.dataset.theme===`dark`;if(t.documentElement.classList.toggle(`dark-mode`,a),t.body.classList.toggle(`dark-mode`,a),!t.getElementById(`modern-apps-frame-style`)){let e=t.createElement(`style`);e.id=`modern-apps-frame-style`,e.textContent=s,t.head.append(e)}let o=t.getElementById(`saveControls`);if(c.current?.disconnect(),o){let e=()=>n({text:t.getElementById(`changeCount`)?.textContent??`No unsaved changes`,saveDisabled:t.getElementById(`saveAllButton`)?.disabled??!0,discardDisabled:t.getElementById(`discardAllButton`)?.disabled??!0});e(),c.current=new MutationObserver(e),c.current.observe(o,{subtree:!0,childList:!0,characterData:!0,attributes:!0})}if(o&&!t.querySelector(`.apps-guide`)){let e=t.createElement(`aside`);e.className=`apps-guide`,e.innerHTML=`<strong>Editing apps.yaml</strong>Use Edit to stage a value, then save all changes together. Suggested fields such as timezone offer known choices while still accepting a custom value. Hover over a setting name or read its Description column for guidance.`,o.after(e)}let u=t.querySelector(`table`),d=u?.tBodies[0];if(!u||!d)return;u.classList.add(`apps-settings-table`);let f=Array.from(d.rows).filter(e=>e.dataset.argName),p=f.find(e=>e.dataset.argName===`compare_list`);if(p){p.classList.add(`apps-comparison-row`),p.cells[1].colSpan=3;let e=p.cells[1]?.querySelector(`table`),n=Array.from(e?.querySelectorAll(`tr[data-nested-path]`)??[]),r=n.filter(e=>/^compare_list\[\d+\]$/.test(e.dataset.nestedPath??``));if(e&&!p.querySelector(`.apps-comparison-intro`)){let n=t.createElement(`div`);n.className=`apps-comparison-intro`;let i=t.createElement(`div`),a=t.createElement(`h3`);a.textContent=`Tariff comparisons`;let o=t.createElement(`p`);o.textContent=`Each tariff is shown separately, with its import and export periods grouped underneath.`;let s=t.createElement(`span`);s.className=`apps-comparison-count`,s.textContent=r.length+` tariff`+(r.length===1?``:`s`),i.append(a,o),n.append(i,s),e.before(n)}for(let[e,t]of r.entries()){let r=t.dataset.nestedPath??``,i=n.find(e=>e.dataset.nestedPath===r+`.name`)?.cells[1]?.textContent?.trim();t.classList.add(`apps-comparison-card`),t.cells[0]&&(t.cells[0].dataset.itemLabel=i?`Tariff `+(e+1)+`: `+i:`Tariff `+(e+1))}for(let e of n){let t=e.dataset.nestedPath??``,n=t.match(/^compare_list\[\d+\]\.(rates_import|rates_export)$/),r=t.match(/^compare_list\[\d+\]\.(rates_import|rates_export)\[(\d+)\]$/);n?(e.classList.add(`apps-rate-group`),e.cells[0]&&(e.cells[0].dataset.itemLabel=n[1]===`rates_import`?`Import rate periods`:`Export rate periods`)):r&&(e.classList.add(`apps-rate-period`),e.cells[0]&&(e.cells[0].dataset.itemLabel=`Period `+(Number(r[2])+1)))}}let m=Array.from(d.rows).find(e=>!e.dataset.argName);m&&!u.tHead&&u.createTHead().append(m);let h=u.tHead?.rows[0];if(h&&!h.querySelector(`.apps-description-heading`)){let e=t.createElement(`th`);e.className=`apps-description-heading`,e.textContent=`Description`,h.insertBefore(e,h.lastElementChild)}d.querySelectorAll(`.apps-group-row`).forEach(e=>e.remove()),t.querySelector(`.apps-section-nav`)?.remove();let g=[];for(let e of i){let n=f.filter(t=>t!==p&&r(t.dataset.argName??``)===e);if(!n.length)continue;let i=`apps-section-`+e.toLowerCase().replace(/[^a-z0-9]+/g,`-`),a=d.insertRow();a.id=i,a.className=`apps-group-row`,a.dataset.appsGroup=e.toLowerCase();let o=t.createElement(`th`);o.colSpan=4,o.textContent=e,o.dataset.itemCount=n.length+` setting`+(n.length===1?``:`s`),a.append(o),g.push({id:i,label:e});for(let r of n){let n=r.dataset.argName??``,i=l.current[n]?.description??`Custom apps.yaml option.`;r.dataset.appsGroup=e.toLowerCase(),r.cells[0]?.setAttribute(`title`,i);let a=r.querySelector(`.apps-description`);a||(a=t.createElement(`td`),a.className=`apps-description`,r.insertBefore(a,r.lastElementChild)),a.textContent=i,d.append(r);let o=n===`timezone`&&typeof Intl.supportedValuesOf==`function`?Intl.supportedValuesOf(`timeZone`):[],s=r.querySelector(`.edit-button`);o.length&&s&&!s.dataset.choiceEditor&&(s.dataset.choiceEditor=`true`,s.addEventListener(`click`,()=>queueMicrotask(()=>{let e=t.getElementById(`input_${r.id.replace(`row_`,``)}`);if(!e)return;let n=t.createElement(`datalist`);n.id=`options_${r.id}`,n.append(...o.map(e=>{let n=t.createElement(`option`);return n.value=e,n})),e.classList.add(`apps-choice-input`),e.setAttribute(`list`,n.id),e.setAttribute(`placeholder`,`Choose or enter a custom value`),e.after(n)})))}}if(p){let e=d.insertRow();e.id=`apps-section-tariff-comparison`,e.className=`apps-group-row apps-comparison-heading`,e.dataset.appsGroup=`tariffs`;let n=t.createElement(`th`);n.colSpan=4,n.textContent=`Tariff comparison`,n.dataset.itemCount=`Configured scenarios`,e.append(n),d.append(p),g.push({id:e.id,label:`Tariff comparison`})}if(g.length){let e=t.createElement(`nav`);e.className=`apps-section-nav`,e.setAttribute(`aria-label`,`Apps sections`);let n=t.createElement(`strong`);n.textContent=`Jump to`,e.append(n);for(let n of g){let r=t.createElement(`a`);r.href=`#`+n.id,r.textContent=n.label,e.append(r)}let r=t.querySelector(`.apps-guide`);r?r.after(e):u.before(e)}}return(0,a.useEffect)(()=>{let e=!0;return fetch(`../api/apps_schema`,{cache:`no-store`}).then(e=>e.ok?e.json():Promise.reject(Error(`HTTP ${e.status}`))).then(t=>{e&&(l.current=t.$defs?.predbatApp?.properties??{},u())}).catch(()=>void 0),()=>{e=!1}},[]),(0,a.useEffect)(()=>{let e=new MutationObserver(u);return e.observe(document.documentElement,{attributes:!0,attributeFilter:[`data-theme`]}),()=>{e.disconnect(),c.current?.disconnect()}},[]),(0,o.jsxs)(`section`,{className:`apps-page`,children:[(0,o.jsxs)(`header`,{className:`apps-page-header`,children:[(0,o.jsxs)(`div`,{children:[(0,o.jsx)(`h1`,{children:`Apps`}),(0,o.jsx)(`p`,{children:`Review and update the active values loaded from apps.yaml.`})]}),(0,o.jsxs)(`div`,{className:`apps-page-actions`,"aria-label":`Pending changes`,children:[(0,o.jsx)(`span`,{role:`status`,children:t.text}),(0,o.jsx)(`button`,{type:`button`,disabled:t.saveDisabled,onClick:()=>e.current?.contentDocument?.getElementById(`saveAllButton`)?.click(),children:`Save changes`}),(0,o.jsx)(`button`,{type:`button`,disabled:t.discardDisabled,onClick:()=>e.current?.contentDocument?.getElementById(`discardAllButton`)?.click(),children:`Discard changes`})]})]}),(0,o.jsx)(`iframe`,{ref:e,className:`apps-frame`,src:`../apps`,title:`Predbat apps.yaml settings`,onLoad:u})]})}export{c as default};