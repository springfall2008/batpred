# Modern UI conventions

## Meaningful colours

- **Blue**: battery charging and charge actions.
- **Purple**: export power and export actions.
- **Yellow**: solar generation and solar forecast.
- **Green**: normal live demand, completed/healthy state, and enabled controls.
- **Muted grey**: inactive, unavailable, or zero-power values.

Use the existing CSS custom properties instead of introducing page-specific
colour values. Log and code panels are dark in every theme; use the
`--color-console-*` properties there. For text in a meaningful colour use its
`-text` property (`--color-danger-text`, `--color-charge-text` and so on),
which is dark or light enough to read.

## Buttons, switches and page layout

- Use the shared `.button` class from `src/styles/controls.css`, with
  `is-primary` for a page's main action, `is-danger` for one that is hard to
  undo and `aria-pressed` for one of a set of choices. Page styles only
  position it.
- An on/off setting is a checkbox with `role="switch"` and the `.switch` class,
  inside a label. It is green when on.
- A page starts with a `header` holding a 1.5rem `h1` and one line of muted
  text, uses the full width, and puts its content in bordered panels.

## Plan table

- The table remains horizontally scrollable on narrow screens; do not clip
  cells or hide data to force it to fit.
- Use compact column labels on mobile.
- Actions remain legible pills. A split slot displays one pill for each planned
  action.
- Tooltips explain an action or event without duplicating visible labels.
- Keep manual-override controls available on future slots only.

## Responsive layout

- Pages must not create horizontal scrolling on the document itself. Any wide
  content belongs in a deliberately scrollable container.
- Cards in a group should share a width and align their primary values.
- Avoid fixed widths where a grid or flex layout can adapt to Home Assistant
  panels, desktop windows, and mobile screens.

## Accessibility and interaction

- Every icon-only control needs an accessible name or visible tooltip.
- A control with visible text keeps that text in its accessible name, or voice
  control cannot find it.
- An `aria-label` on a `div` or `span` needs a `role`, usually `group`.
- A box that scrolls and holds nothing to focus needs `tabIndex={0}`,
  `role="region"` and a label.
- Something to press is at least 24 px each way, and 44 px on a touch screen
  where there is room.
- Keep visible keyboard focus states.
- Do not rely on colour alone to convey a planned action or warning.
- Respect the existing light, dark and automatic theme settings.
- Ask with `ConfirmDialog`, not `window.confirm()`: a browser that suppresses
  dialogs answers "no" without showing anything.
