# Skills Editor UI Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Apply the app's dark design language to the skills editor — dark backgrounds, purple accents, styled node cards and panels — without changing the 3-column layout or ReactFlow behaviour.

**Architecture:** All changes are purely cosmetic inline-style and className updates inside one file. No new files, no new dependencies. The `isDirty` state is the only new logic addition. Tasks are ordered by UI zone: top bar → palette → canvas/nodes → properties panel.

**Tech Stack:** Next.js 14 (App Router), React, @xyflow/react, Tailwind CSS, inline styles matching existing app design tokens.

---

## Design Token Reference

| Token | Value |
|---|---|
| Page bg | `#0A0A0F` |
| Panel bg | `#111118` |
| Card / input bg | `#16161F` |
| Accent | `#7C6EFA` |
| Accent bg | `rgba(124,110,250,0.08)` |
| Border default | `rgba(255,255,255,0.08)` |
| Border input | `rgba(255,255,255,0.1)` |
| Text primary | `#F0EFFF` |
| Text muted | `rgba(240,239,255,0.45)` |
| Text label | `rgba(240,239,255,0.28)` |
| Destructive | `#E24B4A` |
| Dirty indicator | `#F59E0B` |

---

## Files Changed

- **Modify:** `smax_frontend/app/dashboard/skills/editor/page.tsx`
  - Task 1: imports + isDirty state + top bar
  - Task 2: left palette
  - Task 3: SmaxNode card component + canvas zone
  - Task 4: PropertiesPanel component

---

## Task 1: Imports, isDirty state, and top bar

**Files:**
- Modify: `smax_frontend/app/dashboard/skills/editor/page.tsx`

- [ ] **Step 1: Update imports — add ReactFlow change types**

Replace the existing `@xyflow/react` import line:

```typescript
import {
  ReactFlow, Background, BackgroundVariant, Controls,
  addEdge, useNodesState, useEdgesState, useReactFlow,
  Handle, Position, ReactFlowProvider,
  type OnConnect, type Node, type Edge, type NodeProps,
  type NodeChange, type EdgeChange,
} from "@xyflow/react";
```

- [ ] **Step 2: Add `isDirty` state inside `SkillEditorInner`**

After `const [saving, setSaving] = useState(false);` add:

```typescript
const [isDirty, setIsDirty] = useState(false);
```

- [ ] **Step 3: Replace `onNodesChange` / `onEdgesChange` with dirty-aware wrappers**

After the existing `useNodesState` / `useEdgesState` declarations add:

```typescript
const handleNodesChange = useCallback((changes: NodeChange[]) => {
  onNodesChange(changes);
  const isContent = changes.some(c => c.type !== "select" && c.type !== "dimensions");
  if (isContent) setIsDirty(true);
}, [onNodesChange]);

const handleEdgesChange = useCallback((changes: EdgeChange[]) => {
  onEdgesChange(changes);
  if (changes.some(c => c.type !== "select")) setIsDirty(true);
}, [onEdgesChange]);
```

- [ ] **Step 4: Mark dirty in `updateNodeData`**

Replace the existing `updateNodeData` callback:

```typescript
const updateNodeData = useCallback((id: string, key: string, value: string | Param[]) => {
  setNodes((nds) => nds.map((n) => n.id === id ? { ...n, data: { ...n.data, [key]: value } } : n));
  setSelectedNode((prev) => prev?.id === id ? { ...prev, data: { ...prev.data, [key]: value } } : prev);
  setIsDirty(true);
}, [setNodes]);
```

- [ ] **Step 5: Reset `isDirty` on successful save**

In `handleSave`, after both the update and create success toast calls add `setIsDirty(false);`:

```typescript
// after update
toast.success("Skill updated.", { id: tid });
setIsDirty(false);

// after create
toast.success("Skill saved!", { id: tid });
setIsDirty(false);
```

- [ ] **Step 6: Update the outer page wrapper background**

Replace:
```tsx
<div className="flex flex-col h-screen overflow-hidden">
```
With:
```tsx
<div className="flex flex-col h-screen overflow-hidden" style={{ backgroundColor: "#0A0A0F" }}>
```

- [ ] **Step 7: Replace the top bar JSX**

Replace the entire top bar `<div className="h-12 border-b bg-background ...">` block with:

```tsx
{/* Top bar */}
<div className="h-12 flex items-center justify-between px-4 shrink-0 z-10"
  style={{ backgroundColor: "#111118", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
  <Link href="/dashboard/skills"
    className="flex items-center justify-center w-7 h-7 rounded-lg transition-colors hover:bg-white/5"
    style={{ border: "1px solid rgba(255,255,255,0.1)", color: "rgba(240,239,255,0.5)" }}>
    <ArrowLeft className="h-3.5 w-3.5" />
  </Link>
  <input
    value={skillName}
    onChange={(e) => { setSkillName(e.target.value); setIsDirty(true); }}
    spellCheck={false}
    className="bg-transparent text-sm font-medium text-center outline-none w-52 py-0.5"
    style={{ color: "#F0EFFF", borderBottom: "1px solid rgba(255,255,255,0.15)" }}
  />
  <div className="relative">
    {isDirty && (
      <span className="absolute -top-1 -right-1 w-2 h-2 rounded-full z-10"
        style={{ backgroundColor: "#F59E0B" }} />
    )}
    <button
      type="button"
      disabled={saving}
      onClick={handleSave}
      className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium transition-opacity disabled:opacity-50"
      style={{ backgroundColor: "#7C6EFA", color: "white" }}>
      {saving
        ? <><Loader2 className="h-3.5 w-3.5 animate-spin" />Saving…</>
        : <><Save className="h-3.5 w-3.5" />{isEdit ? "Save changes" : "Save Skill"}</>}
    </button>
  </div>
</div>
```

- [ ] **Step 8: Verify visually**

Run `cd smax_frontend && npm run dev`, open `http://localhost:3000/dashboard/skills/editor`.  
Check: dark top bar, styled back button, amber dot appears after editing the skill name.

- [ ] **Step 9: Commit**

```bash
git add smax_frontend/app/dashboard/skills/editor/page.tsx
git commit -m "feat: skills editor dark top bar + isDirty indicator"
```

---

## Task 2: Left palette

**Files:**
- Modify: `smax_frontend/app/dashboard/skills/editor/page.tsx`

- [ ] **Step 1: Replace the palette container div**

Find the palette `<div className="w-44 border-r bg-background p-3 ...">` and replace it with:

```tsx
{/* Palette */}
<div className="w-[200px] p-3 overflow-y-auto shrink-0 space-y-4"
  style={{ backgroundColor: "#111118", borderRight: "1px solid rgba(255,255,255,0.08)" }}>
```

- [ ] **Step 2: Replace the section header `<p>`**

Find:
```tsx
<p className="text-[10px] font-semibold tracking-widest uppercase text-muted-foreground mb-2">
  {section}
</p>
```

Replace with:
```tsx
<p className="text-[10px] font-bold tracking-widest uppercase mb-2"
  style={{ color: "rgba(240,239,255,0.28)" }}>
  {section}
</p>
```

- [ ] **Step 3: Replace the node drag item div**

Find the `<div key={type} draggable ...>` block and replace it with:

```tsx
<div
  key={type}
  draggable
  onDragStart={() => { dragType.current = type; }}
  className="flex items-center gap-2 p-2 rounded-lg cursor-grab active:cursor-grabbing select-none transition-colors hover:bg-[rgba(124,110,250,0.08)]"
  style={{
    backgroundColor: "#16161F",
    border: "1px solid rgba(255,255,255,0.08)",
  }}
>
  <span className="h-7 w-7 rounded-md flex items-center justify-center text-sm shrink-0"
    style={{ background: def.iconBg }}>
    {def.icon}
  </span>
  <div className="min-w-0">
    <p className="text-xs font-semibold leading-tight truncate" style={{ color: "#F0EFFF" }}>
      {def.label}
    </p>
    <p className="text-[10px]" style={{ color: "rgba(240,239,255,0.45)" }}>
      {def.desc}
    </p>
  </div>
</div>
```

- [ ] **Step 4: Verify visually**

Check: 200px wide dark palette, muted section headers, node items with dark card style and subtle purple hover.

- [ ] **Step 5: Commit**

```bash
git add smax_frontend/app/dashboard/skills/editor/page.tsx
git commit -m "feat: skills editor dark palette"
```

---

## Task 3: SmaxNode cards and canvas

**Files:**
- Modify: `smax_frontend/app/dashboard/skills/editor/page.tsx`

- [ ] **Step 1: Replace the `SmaxNode` component entirely**

Find `function SmaxNode(...)` and replace the whole component with:

```tsx
function SmaxNode({ data, selected }: NodeProps) {
  const d = data as NodeData & { type: string };
  const def = DEFS[d.type];
  if (!def) return null;

  return (
    <div
      className="rounded-xl w-52 transition-all"
      style={{
        backgroundColor: "#16161F",
        border: selected ? "1px solid #7C6EFA" : "1px solid rgba(255,255,255,0.1)",
        boxShadow: selected ? "0 0 0 3px rgba(124,110,250,0.2)" : undefined,
      }}
    >
      {/* Input handles */}
      {def.inputs.map((port, i) => (
        <Handle
          key={`in-${port}`}
          type="target"
          position={Position.Left}
          id={port}
          style={{
            top: `${((i + 1) / (def.inputs.length + 1)) * 100}%`,
            background: "#94a3b8",
            width: 10, height: 10,
            border: "2px solid #16161F",
          }}
        />
      ))}

      {/* Header */}
      <div className="flex items-center gap-2 px-3 py-2.5 rounded-t-xl"
        style={{ backgroundColor: "#111118", borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
        <span className="h-7 w-7 rounded-lg flex items-center justify-center text-sm shrink-0"
          style={{ background: def.iconBg }}>
          {def.icon}
        </span>
        <span className="text-xs font-semibold leading-tight" style={{ color: "#F0EFFF" }}>
          {def.label}
        </span>
      </div>

      {/* Summary */}
      <div className="px-3 py-2 text-[11px] truncate" style={{ color: "rgba(240,239,255,0.45)" }}>
        {def.summary(d)}
      </div>

      {/* Output port labels */}
      {def.outputs.length > 1 && (
        <div className="px-3 pb-2 flex justify-end gap-3">
          {def.outputs.map((port) => (
            <span key={port} className={cn(
              "text-[9px] font-semibold uppercase",
              port === "error" || port === "false" ? "text-red-400" : "text-green-500"
            )}>
              {port}
            </span>
          ))}
        </div>
      )}

      {/* Output handles */}
      {def.outputs.map((port, i) => (
        <Handle
          key={`out-${port}`}
          type="source"
          position={Position.Right}
          id={port}
          style={{
            top: `${((i + 1) / (def.outputs.length + 1)) * 100}%`,
            background: port === "error" || port === "false" ? "#ef4444" : "#22c55e",
            width: 10, height: 10,
            border: "2px solid #16161F",
          }}
        />
      ))}
    </div>
  );
}
```

- [ ] **Step 2: Update the canvas container div**

Find `{/* Canvas */}` and its wrapping `<div className="flex-1 relative">`. Replace with:

```tsx
{/* Canvas */}
<div className="flex-1 relative" style={{ backgroundColor: "#0A0A0F" }}>
```

- [ ] **Step 3: Update the floating toolbar buttons**

Replace the two `<Button variant="outline" size="sm" className="h-7 text-xs shadow-sm bg-background"...>` buttons with:

```tsx
<div className="absolute top-3 left-1/2 -translate-x-1/2 z-10 flex gap-2">
  <button
    type="button"
    onClick={autoLayout}
    className="h-7 px-3 rounded-lg text-xs transition-colors hover:bg-white/5"
    style={{ backgroundColor: "#111118", border: "1px solid rgba(255,255,255,0.12)", color: "#F0EFFF" }}>
    Auto Layout
  </button>
  <button
    type="button"
    onClick={() => { setNodes([]); setEdges([]); setSelectedNode(null); }}
    className="h-7 px-3 rounded-lg text-xs transition-colors hover:bg-white/5"
    style={{ backgroundColor: "#111118", border: "1px solid rgba(255,255,255,0.12)", color: "#F0EFFF" }}>
    Clear
  </button>
</div>
```

- [ ] **Step 4: Update the ReactFlow dot grid color and pass the dirty-aware handlers**

Find the `<ReactFlow ...>` component and update:
1. Change `onNodesChange={onNodesChange}` → `onNodesChange={handleNodesChange}`
2. Change `onEdgesChange={onEdgesChange}` → `onEdgesChange={handleEdgesChange}`
3. Update the `<Background>` component:

```tsx
<Background variant={BackgroundVariant.Dots} gap={20} size={1} color="rgba(255,255,255,0.06)" />
```

- [ ] **Step 5: Add dark styling to ReactFlow Controls**

After the `<Background />` line add a `<style>` override for the ReactFlow controls:

```tsx
<style>{`
  .react-flow__controls {
    background: #111118 !important;
    border: 1px solid rgba(255,255,255,0.08) !important;
    border-radius: 8px !important;
    overflow: hidden;
  }
  .react-flow__controls-button {
    background: #111118 !important;
    border-bottom-color: rgba(255,255,255,0.08) !important;
    fill: rgba(240,239,255,0.6) !important;
  }
  .react-flow__controls-button:hover {
    background: rgba(124,110,250,0.08) !important;
  }
`}</style>
```

- [ ] **Step 6: Verify visually**

Check: dark canvas, subtle dot grid, dark node cards with purple selected ring, dark floating buttons, dark Controls widget.

- [ ] **Step 7: Commit**

```bash
git add smax_frontend/app/dashboard/skills/editor/page.tsx
git commit -m "feat: skills editor dark canvas and node cards"
```

---

## Task 4: Properties panel

**Files:**
- Modify: `smax_frontend/app/dashboard/skills/editor/page.tsx`

- [ ] **Step 1: Replace the empty state in `PropertiesPanel`**

Find the `if (!node)` return block and replace with:

```tsx
if (!node) {
  return (
    <div className="flex flex-col items-center justify-center h-full gap-3 text-center px-4">
      <div className="h-10 w-10 rounded-xl flex items-center justify-center text-lg"
        style={{ backgroundColor: "rgba(255,255,255,0.04)", border: "1px solid rgba(255,255,255,0.08)" }}>
        ◻
      </div>
      <p className="text-xs" style={{ color: "rgba(240,239,255,0.4)" }}>
        Select a node to configure it
      </p>
    </div>
  );
}
```

- [ ] **Step 2: Replace the node header row in `PropertiesPanel`**

Find `<div className="flex items-center gap-2 px-4 py-3 border-b shrink-0">` and replace with:

```tsx
<div className="flex items-center gap-2 px-4 py-3 shrink-0"
  style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
  <span className="h-6 w-6 rounded flex items-center justify-center text-sm"
    style={{ background: def.iconBg }}>
    {def.icon}
  </span>
  <span className="text-sm font-semibold" style={{ color: "#F0EFFF" }}>{def.label}</span>
</div>
```

- [ ] **Step 3: Update all `<Label>` components in the fields loop**

Replace every:
```tsx
<Label className="text-xs font-semibold">{field.label}</Label>
```
and the Parameters label with:
```tsx
<Label className="text-[11px] font-semibold tracking-widest uppercase"
  style={{ color: "rgba(240,239,255,0.45)" }}>
  {field.label}
</Label>
```

There is also a standalone `<Label className="text-xs font-semibold">Parameters</Label>` — apply the same style.

- [ ] **Step 4: Update all `<Input>` components in the fields loop and parameters table**

Replace every `<Input ... className="h-7 text-xs" placeholder="...">` (there are several in the params table) with the dark style:

```tsx
<Input
  value={...}
  onChange={...}
  className="h-7 text-xs"
  placeholder="..."
  style={{ backgroundColor: "#0A0A0F", borderColor: "rgba(255,255,255,0.1)", color: "#F0EFFF" }}
/>
```

Apply to: both param name/type inputs, and any text field inputs (`field.type === "text"`):

```tsx
{field.type === "text" && (
  <Input
    value={(d[field.key] as string) || ""}
    placeholder={"ph" in field ? field.ph : ""}
    onChange={(e) => onUpdate(node.id, field.key, e.target.value)}
    className="text-xs h-8"
    style={{ backgroundColor: "#0A0A0F", borderColor: "rgba(255,255,255,0.1)", color: "#F0EFFF" }}
  />
)}
```

- [ ] **Step 5: Update the `<Textarea>` component**

Replace:
```tsx
<Textarea value={...} placeholder={...} onChange={...}
  rows={4} className="text-xs resize-none font-mono" />
```
With:
```tsx
<Textarea
  value={(d[field.key] as string) || ""}
  placeholder={"ph" in field ? field.ph : ""}
  onChange={(e) => onUpdate(node.id, field.key, e.target.value)}
  rows={4}
  className="text-xs resize-none font-mono"
  style={{ backgroundColor: "#0A0A0F", borderColor: "rgba(255,255,255,0.1)", color: "#F0EFFF" }}
/>
```

- [ ] **Step 6: Update the `<select>` dropdown**

Replace:
```tsx
<select value={...} onChange={...}
  className="w-full border rounded-md px-2 py-1.5 text-xs bg-background focus:outline-none focus:ring-1 focus:ring-primary">
```
With:
```tsx
<select
  value={(d[field.key] as string) || field.opts[0]}
  onChange={(e) => onUpdate(node.id, field.key, e.target.value)}
  className="w-full rounded-md px-2 py-1.5 text-xs appearance-none focus:outline-none"
  style={{ backgroundColor: "#0A0A0F", border: "1px solid rgba(255,255,255,0.1)", color: "#F0EFFF" }}>
  {field.opts.map((o) => <option key={o} value={o}>{o}</option>)}
</select>
```

- [ ] **Step 7: Replace the "Add Parameter" button**

Find `<Button variant="outline" size="sm" className="text-xs gap-1 h-7" onClick={...}>` and replace with:

```tsx
<button
  type="button"
  onClick={() => onUpdate(node.id, "params", [...params, { name: "", type: "string" }])}
  className="flex items-center gap-1 text-xs h-7 px-2 rounded-lg transition-colors hover:bg-white/5"
  style={{ border: "1px solid rgba(255,255,255,0.1)", color: "#7C6EFA" }}>
  <Plus className="h-3 w-3" /> Add Parameter
</button>
```

- [ ] **Step 8: Replace the delete button at the bottom**

Find `<div className="border-t p-3 shrink-0">` and replace the whole block with:

```tsx
<div className="p-3 shrink-0" style={{ borderTop: "1px solid rgba(255,255,255,0.08)" }}>
  <button
    type="button"
    onClick={onDelete}
    className="w-full py-2 rounded-lg text-xs font-medium flex items-center justify-center gap-1.5 transition-colors hover:bg-[rgba(226,75,74,0.2)]"
    style={{ backgroundColor: "rgba(226,75,74,0.12)", color: "#E24B4A", border: "1px solid rgba(226,75,74,0.25)" }}>
    <Trash2 className="h-3.5 w-3.5" /> Delete Node
  </button>
</div>
```

- [ ] **Step 9: Update the properties panel container in the main render**

Find `{/* Properties panel */}` and its `<div className="w-72 border-l bg-background shrink-0 ...">` and replace with:

```tsx
{/* Properties panel */}
<div className="w-72 shrink-0 flex flex-col overflow-hidden"
  style={{ backgroundColor: "#111118", borderLeft: "1px solid rgba(255,255,255,0.08)" }}>
  <div className="px-4 py-2.5 shrink-0"
    style={{ borderBottom: "1px solid rgba(255,255,255,0.08)" }}>
    <p className="text-[10px] font-bold uppercase tracking-widest"
      style={{ color: "rgba(240,239,255,0.28)" }}>Properties</p>
  </div>
  <div className="flex-1 overflow-hidden">
    <PropertiesPanel node={selectedNode} onUpdate={updateNodeData} onDelete={deleteSelected} />
  </div>
</div>
```

- [ ] **Step 10: Verify the full editor visually**

Run `npm run dev`, open `/dashboard/skills/editor` and `/dashboard/skills/editor?id=<any-skill-id>`.

Check:
- [ ] All 4 zones are dark — no white surfaces
- [ ] Node cards show purple ring when selected
- [ ] Properties panel inputs are dark
- [ ] Amber dot on save button after editing anything
- [ ] Dot disappears after saving
- [ ] Empty state shows centered icon (no selected node)

- [ ] **Step 11: Final commit**

```bash
git add smax_frontend/app/dashboard/skills/editor/page.tsx
git commit -m "feat: skills editor dark properties panel — full UI redesign complete"
```
