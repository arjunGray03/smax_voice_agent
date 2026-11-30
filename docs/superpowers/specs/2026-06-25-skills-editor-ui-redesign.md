# Skills Editor UI Redesign

**Date:** 2026-06-25
**Scope:** `smax_frontend/app/dashboard/skills/editor/page.tsx`
**Goal:** Dark theme + visual polish to match the rest of the app (create agent page design language). 3-column layout (palette | canvas | properties) is preserved.

---

## Design Tokens (from existing app)

| Token | Value |
|---|---|
| Page background | `#0A0A0F` |
| Panel background | `#111118` |
| Card / input background | `#16161F` |
| Primary accent | `#7C6EFA` |
| Primary accent bg | `rgba(124,110,250,0.08)` |
| Border default | `rgba(255,255,255,0.08)` |
| Border input | `rgba(255,255,255,0.1)` |
| Text primary | `#F0EFFF` |
| Text muted | `rgba(240,239,255,0.45)` |
| Text label | `rgba(240,239,255,0.28)` |
| Destructive | `#E24B4A` |
| Canvas dot color | `rgba(255,255,255,0.06)` |

---

## Section 1 — Top Bar

- Background: `#111118`, bottom border `rgba(255,255,255,0.08)`
- **Back button**: `w-7 h-7` icon button, border `rgba(255,255,255,0.1)`, color `rgba(240,239,255,0.5)` — same style as ← on create agent page
- **Skill name input**: centered, transparent bg, no box border, subtle bottom underline on focus. Reads as an editable title.
- **Unsaved changes indicator**: small amber dot (`#F59E0B`) overlaid on the Save button when `isDirty === true`. `isDirty` is set to `true` on any node, edge, or name change; reset to `false` on successful save.
- **Save button**: `#7C6EFA` background, white text — matches "Save assistant" button on create agent page.

---

## Section 2 — Left Palette

- Width: 200px (up from 144px)
- Background: `#111118`, right border `rgba(255,255,255,0.08)`
- **Section headers**: `text-[10px] font-bold uppercase tracking-widest`, color `rgba(240,239,255,0.28)`
- **Node drag items**:
  - Default: `#16161F` bg, `rgba(255,255,255,0.08)` border, rounded-lg
  - Hover: `rgba(124,110,250,0.08)` bg, `rgba(124,110,250,0.3)` border
  - Icon badge: keep existing colored emoji backgrounds (visual landmark per node type)
  - Label: `text-xs font-semibold #F0EFFF`
  - Description: `text-[10px] rgba(240,239,255,0.45)`

---

## Section 3 — Canvas & Node Cards

**Canvas:**
- Background: `#0A0A0F`
- ReactFlow dot grid: `rgba(255,255,255,0.06)`
- Auto Layout / Clear toolbar buttons: dark outline style, `#111118` bg, `rgba(255,255,255,0.08)` border
- ReactFlow Controls: `#111118` bg, border `rgba(255,255,255,0.08)`, icon color `rgba(240,239,255,0.6)`

**SmaxNode cards (200px wide, unchanged):**
- Background: `#16161F`
- Default border: `rgba(255,255,255,0.1)`
- Selected: `#7C6EFA` border + box-shadow `0 0 0 3px rgba(124,110,250,0.2)`
- Header: `#111118` bg, colored icon badge unchanged, label `text-xs font-semibold #F0EFFF`
- Summary row: `text-[11px] rgba(240,239,255,0.45)`, truncated
- Port labels (true/false, success/error): keep green/red colors
- Handles: unchanged (white border, green/red/slate fill)

---

## Section 4 — Properties Panel

- Width: 288px (unchanged)
- Background: `#111118`, left border `rgba(255,255,255,0.08)`
- **Panel header**: `text-[10px] font-bold uppercase tracking-widest rgba(240,239,255,0.28)`, bottom border `rgba(255,255,255,0.08)` — matches column headers on create agent page
- **Empty state**: centered `◻` icon + "Select a node to configure it" in `rgba(240,239,255,0.4)`
- **Node header** (when node selected): colored icon badge + node type label, bottom border separator
- **Field labels**: `text-[11px] font-semibold tracking-widest uppercase rgba(240,239,255,0.45)` — matches `FieldLabel` component
- **Text inputs**: `#0A0A0F` bg, `rgba(255,255,255,0.1)` border, `#F0EFFF` text
- **Textareas**: same as inputs, `font-mono text-xs`, `resize-none`
- **Select dropdowns**: same dark `NativeSelect` style as create agent page
- **Parameters table**: inputs styled like pronunciation rules rows on create agent page
- **Delete Node button**: pinned at bottom with top border separator, `#E24B4A` destructive style

---

## `isDirty` State

Track unsaved changes with a boolean `isDirty` state:
- Initialise `false`
- Set `true` on: `onNodesChange`, `onEdgesChange`, skill name input change
- Set `false` on: successful save (create or update)
- Do NOT set dirty during initial load (when loading an existing skill's data)

---

## Files Changed

- `smax_frontend/app/dashboard/skills/editor/page.tsx` — all styling changes inline (no new files needed)

---

## Out of Scope

- Layout structure changes (3-column preserved)
- ReactFlow version upgrades
- New node types
- Keyboard shortcuts
- Node search / filter
