# 1ElevenLabs Design System Migration Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restyle the SMAX Next.js frontend to match the ElevenLabs visual design language — pure black backgrounds, neutral gray palette, purple/magenta gradient accents, Geist font, tight uppercase headings, and pill-shaped buttons.

**Architecture:** All color tokens live in two places: CSS custom properties in `globals.css` and the Tailwind `extend.colors` block in `tailwind.config.ts`. Typography is controlled via `layout.tsx` (font import) and CSS base layer rules in `globals.css`. Components with hardcoded inline `style={{}}` color values are updated file-by-file after the token layer is migrated.

**Tech Stack:** Next.js 15, Tailwind CSS v3, shadcn/ui (Radix), `next/font/google` (Geist), TypeScript

---

## Color Mapping Reference

| Current SMAX               | ElevenLabs Equivalent      | Usage                   |
| -------------------------- | -------------------------- | ----------------------- |
| `#0A0A0F`                | `#000000`                | Page background         |
| `#111118`                | `#111111`                | Sidebar / surface       |
| `#16161F`                | `#1A1A1A`                | Card background         |
| `#7C6EFA`                | `#C47DE5`                | Primary accent (purple) |
| `rgba(124,110,250,0.12)` | `rgba(196,125,229,0.12)` | Accent dim background   |
| `rgba(124,110,250,0.3)`  | `rgba(196,125,229,0.3)`  | Accent border           |
| `#F0EFFF`                | `#FFFFFF`                | Primary text            |
| `#9794B8`                | `#A0A0A0`                | Secondary text          |
| `rgba(240,239,255,0.5)`  | `#767676`                | Muted text              |
| `rgba(240,239,255,0.28)` | `#525252`                | Hint / label text       |
| `rgba(255,255,255,0.08)` | `rgba(255,255,255,0.08)` | Subtle border (keep)    |
| `#2A2A3E`                | `#292929`                | Input/card border       |
| `#1DB884` (teal)         | `#1DB884` (keep)         | Success / active state  |

---

## File Map

| File                                            | Action | What changes                                     |
| ----------------------------------------------- | ------ | ------------------------------------------------ |
| `smax_frontend/app/globals.css`               | Modify | CSS custom properties (colors + typography base) |
| `smax_frontend/app/layout.tsx`                | Modify | Font: Inter → Geist                             |
| `smax_frontend/tailwind.config.ts`            | Modify | Tailwind color tokens                            |
| `smax_frontend/components/ui/button.tsx`      | Modify | Pill shape + gradient variant                    |
| `smax_frontend/components/ui/card.tsx`        | Modify | More rounded corners (24px)                      |
| `smax_frontend/components/ui/input.tsx`       | Modify | Updated border + focus ring color                |
| `smax_frontend/components/layout/Sidebar.tsx` | Modify | Replace hardcoded`#7C6EFA` → `#C47DE5`      |
| `smax_frontend/app/login/page.tsx`            | Modify | Replace hardcoded accent + text colors           |
| `smax_frontend/app/register/page.tsx`         | Modify | Replace hardcoded accent + text colors           |
| `smax_frontend/app/dashboard/page.tsx`        | Modify | Replace hardcoded colors                         |
| `smax_frontend/app/dashboard/layout.tsx`      | Modify | Replace hardcoded colors if any                  |

---

## Task 1: CSS Design Tokens + Typography Base

**Files:**

- Modify: `smax_frontend/app/globals.css`

- [ ] **Step 1: Replace the `:root` CSS custom properties block**

Open `smax_frontend/app/globals.css` and replace the entire `:root { ... }` block inside the first `@layer base` with:

```css
@layer base {
  :root {
    /* shadcn/ui semantic tokens — ElevenLabs neutral palette */
    --background: 0 0% 0%;           /* #000000 */
    --foreground: 0 0% 100%;         /* #FFFFFF */

    --card: 0 0% 10%;                /* #1A1A1A */
    --card-foreground: 0 0% 100%;

    --popover: 0 0% 7%;              /* #111111 */
    --popover-foreground: 0 0% 100%;

    --primary: 286 67% 64%;          /* #C47DE5 */
    --primary-foreground: 0 0% 100%;

    --secondary: 0 0% 16%;           /* #292929 */
    --secondary-foreground: 0 0% 100%;

    --muted: 0 0% 16%;
    --muted-foreground: 0 0% 46%;    /* #767676 */

    --accent: 286 55% 56%;           /* #A94BD2 */
    --accent-foreground: 0 0% 100%;

    --destructive: 2 80% 60%;        /* #EB524B */
    --destructive-foreground: 0 0% 100%;

    --border: 0 0% 16%;              /* #292929 */
    --input: 0 0% 11%;               /* #1C1C1C */
    --ring: 286 67% 64%;             /* #C47DE5 */

    --radius: 0.75rem;

    --sidebar: 0 0% 7%;              /* #111111 */
    --sidebar-foreground: 0 0% 100%;
    --sidebar-border: 0 0% 16%;

    /* ElevenLabs-style SMAX design tokens */
    --smax-purple:        #C47DE5;
    --smax-purple-hover:  #A94BD2;
    --smax-purple-dim:    rgba(196, 125, 229, 0.12);
    --smax-purple-glow:   rgba(196, 125, 229, 0.25);
    --smax-purple-border: rgba(196, 125, 229, 0.3);
    --smax-teal:          #1DB884;
    --smax-black:         #000000;
    --smax-surface:       #111111;
    --smax-card:          #1A1A1A;
    --smax-border:        rgba(255, 255, 255, 0.08);
    --smax-border-hover:  rgba(255, 255, 255, 0.16);
    --smax-text:          #FFFFFF;
    --smax-secondary:     #A0A0A0;
    --smax-muted:         #767676;
    --smax-hint:          #525252;

    /* ElevenLabs gradient */
    --smax-gradient: linear-gradient(135deg, #C47DE5, #D65CC8, #F36F1C);
  }
}
```

- [ ] **Step 2: Update the body base styles**

Replace the second `@layer base` block (the one with `* { @apply border-border; }` and `body { ... }`) with:

```css
@layer base {
  * {
    @apply border-border;
  }
  body {
    @apply bg-background text-foreground;
    background-color: #000000;
    font-feature-settings: "rlig" 1, "calt" 1;
  }

  /* ElevenLabs heading style */
  h1, h2, h3, h4 {
    letter-spacing: -0.04em;
    font-weight: 700;
    line-height: 1.1;
  }

  /* Muted body text */
  p {
    color: #A0A0A0;
    line-height: 1.6;
  }
}
```

- [ ] **Step 3: Update ReactFlow controls colors to match new surface**

Find the ReactFlow block at the bottom of the file and update:

```css
.react-flow__controls {
  background: #111111 !important;
  border: 1px solid #292929 !important;
  border-radius: 8px !important;
  overflow: hidden;
}
.react-flow__controls-button {
  background: #111111 !important;
  border-bottom-color: #292929 !important;
  fill: rgba(255, 255, 255, 0.5) !important;
}
.react-flow__controls-button:hover {
  background: rgba(196, 125, 229, 0.08) !important;
}
```

- [ ] **Step 4: Verify file is valid CSS (no syntax errors)**

Run: `npx next lint --dir smax_frontend/app`
Expected: No CSS errors reported.

- [ ] **Step 5: Commit**

```bash
cd smax_frontend && git add app/globals.css && git commit -m "style: migrate CSS design tokens to ElevenLabs palette"
```

---

## Task 2: Font — Inter → Geist

**Files:**

- Modify: `smax_frontend/app/layout.tsx`

Geist is available via `next/font/google` in Next.js 15 and is the closest freely-available match to ElevenLabs' proprietary "Eleven" typeface (clean, modern sans-serif).

- [ ] **Step 1: Replace the font import and application**

Open `smax_frontend/app/layout.tsx` and make these changes:

```tsx
import type { Metadata } from "next";
import { Geist } from "next/font/google";
import { ThemeProvider } from "next-themes";
import { Toaster } from "sonner";
import { AuthProvider } from "@/lib/auth-context";
import "./globals.css";

const geist = Geist({ subsets: ["latin"], variable: "--font-geist" });

export const metadata: Metadata = {
  title: "SMAX — Scalable Multi-Agent AI Voice System",
  description: "Real-time conversational AI platform",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className={`${geist.variable} font-sans`}>
        <ThemeProvider attribute="class" defaultTheme="dark" enableSystem={false}>
          <AuthProvider>
            {children}
          </AuthProvider>
          <Toaster theme="dark" position="top-right" richColors />
        </ThemeProvider>
      </body>
    </html>
  );
}
```

- [ ] **Step 2: Wire the font variable into Tailwind**

Open `smax_frontend/tailwind.config.ts` and add `fontFamily` inside `extend`:

```ts
extend: {
  fontFamily: {
    sans: ["var(--font-geist)", "Arial", "sans-serif"],
  },
  colors: { /* existing colors below */ }
}
```

- [ ] **Step 3: Verify font loads in dev server**

Run: `cd smax_frontend && npm run dev`
Open browser → http://localhost:3000
Expected: Text renders in Geist (clean geometric sans-serif, not the previous Inter).

- [ ] **Step 4: Commit**

```bash
cd smax_frontend && git add app/layout.tsx tailwind.config.ts && git commit -m "style: switch font to Geist for ElevenLabs aesthetic"
```

---

## Task 3: Tailwind Color Tokens

**Files:**

- Modify: `smax_frontend/tailwind.config.ts`

- [ ] **Step 1: Update the SMAX color tokens in the Tailwind config**

Open `smax_frontend/tailwind.config.ts`. Inside `theme.extend.colors`, replace the SMAX-specific entries:

```ts
// Replace existing smax-* entries with:
'smax-purple':  '#C47DE5',
'smax-purple-hover': '#A94BD2',
'smax-teal':    '#1DB884',
'smax-black':   '#000000',
'smax-surface': '#111111',
'smax-card':    '#1A1A1A',
'smax-text':    '#FFFFFF',
'smax-secondary': '#A0A0A0',
'smax-muted':   '#767676',
'smax-hint':    '#525252',
'smax-border':  '#292929',
'smax-n50':     '#F2F2F2',
'smax-n100':    '#E5E5E5',
'smax-n200':    '#DCDCDC',
'smax-n300':    '#BDBDBD',
'smax-n400':    '#949494',
'smax-n500':    '#767676',
'smax-n700':    '#525252',
'smax-n900':    '#3D3D3D',
'smax-n950':    '#292929',
```

- [ ] **Step 2: Verify no TypeScript errors**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 3: Commit**

```bash
cd smax_frontend && git add tailwind.config.ts && git commit -m "style: update Tailwind color tokens to ElevenLabs neutral palette"
```

---

## Task 4: Button Component — Pill Shape + Gradient Variant

**Files:**

- Modify: `smax_frontend/components/ui/button.tsx`

ElevenLabs buttons are fully rounded pills (`border-radius: 999px`). Primary buttons are white-on-black; the accent/gradient button has the purple-magenta-orange gradient.

- [ ] **Step 1: Rewrite button variants**

Replace the entire file contents of `smax_frontend/components/ui/button.tsx`:

```tsx
import * as React from "react"
import { Slot } from "@radix-ui/react-slot"
import { cva, type VariantProps } from "class-variance-authority"
import { cn } from "@/lib/utils"

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-2 whitespace-nowrap rounded-full text-sm font-semibold transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:pointer-events-none disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default:
          "bg-white text-black hover:bg-[#E5E5E5] active:scale-[0.98]",
        gradient:
          "text-white active:scale-[0.98]",
        destructive:
          "bg-[#EB524B] text-white hover:bg-[#c43e38]",
        outline:
          "border border-[#292929] bg-transparent text-white hover:bg-white/[0.06]",
        secondary:
          "bg-[#1A1A1A] text-white border border-[#292929] hover:bg-[#222222]",
        ghost:
          "text-[#A0A0A0] hover:bg-white/[0.06] hover:text-white",
        link:
          "text-[#C47DE5] underline-offset-4 hover:underline",
      },
      size: {
        default: "h-10 px-6 py-2",
        sm: "h-8 px-4 text-xs",
        lg: "h-12 px-8 text-base",
        icon: "h-10 w-10",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, style, ...props }, ref) => {
    const Comp = asChild ? Slot : "button"
    const gradientStyle =
      variant === "gradient"
        ? {
            background: "linear-gradient(135deg, #C47DE5, #D65CC8, #F36F1C)",
            ...style,
          }
        : style
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        style={gradientStyle}
        {...props}
      />
    )
  }
)
Button.displayName = "Button"

export { Button, buttonVariants }
```

- [ ] **Step 2: Verify TypeScript compiles**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 3: Commit**

```bash
cd smax_frontend && git add components/ui/button.tsx && git commit -m "style: pill-shaped buttons with gradient variant (ElevenLabs style)"
```

---

## Task 5: Card + Input — Rounded Corners + ElevenLabs Borders

**Files:**

- Modify: `smax_frontend/components/ui/card.tsx`
- Modify: `smax_frontend/components/ui/input.tsx`

- [ ] **Step 1: Update card.tsx to use larger radius and darker surface**

Open `smax_frontend/components/ui/card.tsx`. Find the `Card` component's `className` and update it to:

```tsx
const Card = React.forwardRef<HTMLDivElement, React.HTMLAttributes<HTMLDivElement>>(
  ({ className, ...props }, ref) => (
    <div
      ref={ref}
      className={cn(
        "rounded-2xl border border-[#292929] bg-[#111111] text-card-foreground shadow-sm",
        className
      )}
      {...props}
    />
  )
)
```

Leave `CardHeader`, `CardTitle`, `CardDescription`, `CardContent`, `CardFooter` unchanged unless they also set a `rounded` class — if they do, update to `rounded-2xl`.

- [ ] **Step 2: Update input.tsx focus ring to use purple accent**

Open `smax_frontend/components/ui/input.tsx`. Find the `Input` component className and update:

```tsx
const Input = React.forwardRef<HTMLInputElement, React.InputHTMLAttributes<HTMLInputElement>>(
  ({ className, type, ...props }, ref) => {
    return (
      <input
        type={type}
        className={cn(
          "flex h-10 w-full rounded-xl border border-[#292929] bg-[#1A1A1A] px-3 py-2 text-sm text-white placeholder:text-[#525252] transition-colors file:border-0 file:bg-transparent file:text-sm file:font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#C47DE5] focus-visible:ring-offset-0 focus-visible:border-[#C47DE5] disabled:cursor-not-allowed disabled:opacity-50",
          className
        )}
        ref={ref}
        {...props}
      />
    )
  }
)
```

- [ ] **Step 3: Verify TypeScript compiles**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 4: Commit**

```bash
cd smax_frontend && git add components/ui/card.tsx components/ui/input.tsx && git commit -m "style: rounded cards and purple-accent inputs (ElevenLabs style)"
```

---

## Task 6: Sidebar — Replace Hardcoded Accent Colors

**Files:**

- Modify: `smax_frontend/components/layout/Sidebar.tsx`

The sidebar has many inline `style={{ color: "#7C6EFA" }}` etc. Replace all occurrences of the old SMAX purple with the ElevenLabs purple.

- [ ] **Step 1: Replace all `#7C6EFA` → `#C47DE5`**

In `smax_frontend/components/layout/Sidebar.tsx`, do a find-and-replace (all occurrences):

- `"#7C6EFA"` → `"#C47DE5"`
- `rgba(124,110,250,0.12)` → `rgba(196,125,229,0.12)`
- `rgba(124,110,250,0.2)` → `rgba(196,125,229,0.2)`
- `rgba(124,110,250,0.15)` → `rgba(196,125,229,0.15)`
- `rgba(124,110,250,0.08)` → `rgba(196,125,229,0.08)`

Also update the background colors of the sidebar and surface:

- `"#111118"` → `"#111111"`
- `"#16161F"` → `"#1A1A1A"`
- `"#F0EFFF"` → `"#FFFFFF"`
- `rgba(240,239,255,0.5)` → `"#767676"`
- `rgba(240,239,255,0.28)` → `"#525252"`
- `rgba(240,239,255,0.7)` → `"#A0A0A0"`
- `rgba(240,239,255,0.4)` → `"#767676"`

- [ ] **Step 2: Verify no TypeScript errors**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 3: Commit**

```bash
cd smax_frontend && git add components/layout/Sidebar.tsx && git commit -m "style: update Sidebar to ElevenLabs purple accent and neutral grays"
```

---

## Task 7: Login & Register Pages — Color Updates

**Files:**

- Modify: `smax_frontend/app/login/page.tsx`
- Modify: `smax_frontend/app/register/page.tsx`

- [ ] **Step 1: Update login/page.tsx inline colors**

In `smax_frontend/app/login/page.tsx`, replace:

| Find            | Replace         |
| --------------- | --------------- |
| `"#7C6EFA"`   | `"#C47DE5"`   |
| `"#0A0A0F"`   | `"#000000"`   |
| `"#0E0B1F"`   | `"#0A0A0A"`   |
| `"#F0EFFF"`   | `"#FFFFFF"`   |
| `"#9794B8"`   | `"#A0A0A0"`   |
| `"#7C6EFA33"` | `"#C47DE533"` |
| `"#16161F"`   | `"#1A1A1A"`   |
| `"#2A2A3E"`   | `"#292929"`   |

Also update the heading typography to match ElevenLabs style. Find the `<h2>` heading in the brand panel and update its class:

```tsx
<h2
  className="text-3xl font-bold mb-4 leading-tight tracking-tight"
  style={{ color: "#FFFFFF", letterSpacing: "-0.04em" }}
>
  Voice AI at scale,
  <br />
  made simple.
</h2>
```

Find the `<h1>` in the form and update:

```tsx
<h1 className="text-2xl font-bold mb-1 tracking-tight" style={{ color: "#FFFFFF", letterSpacing: "-0.03em" }}>
  Welcome back
</h1>
```

Update the `<Button>` for sign-in to use the new gradient variant instead of inline `backgroundColor`:

```tsx
<Button
  type="submit"
  className="w-full"
  variant="gradient"
  disabled={loading}
>
  {loading ? "Signing in…" : "Sign in"}
</Button>
```

- [ ] **Step 2: Apply same color replacements to register/page.tsx**

Open `smax_frontend/app/register/page.tsx` and apply the identical color substitutions as Step 1:

- `"#7C6EFA"` → `"#C47DE5"`
- `"#0A0A0F"` → `"#000000"`
- `"#F0EFFF"` → `"#FFFFFF"`
- `"#9794B8"` → `"#A0A0A0"`
- `"#16161F"` → `"#1A1A1A"`
- `"#2A2A3E"` → `"#292929"`

Update any submit button to use `variant="gradient"`.

- [ ] **Step 3: Verify TypeScript compiles**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 4: Visual verification**

Run: `cd smax_frontend && npm run dev`
Open http://localhost:3000/login
Expected: Pure black background, Geist font, purple gradient sign-in button, `#A0A0A0` secondary text, tight heading letter spacing.

- [ ] **Step 5: Commit**

```bash
cd smax_frontend && git add app/login/page.tsx app/register/page.tsx && git commit -m "style: ElevenLabs colors and typography on login/register pages"
```

---

## Task 8: Dashboard Pages — Color + Typography Updates

**Files:**

- Modify: `smax_frontend/app/dashboard/page.tsx`
- Modify: `smax_frontend/app/dashboard/layout.tsx`
- Modify: `smax_frontend/components/modules/KpiCard.tsx`

- [ ] **Step 1: Read current dashboard/page.tsx to identify hardcoded colors**

Search for `#7C6EFA`, `#F0EFFF`, `#111118`, `#16161F`, `#9794B8` in `smax_frontend/app/dashboard/page.tsx` and replace with the mapping from the Color Mapping Reference table at the top of this plan.

- [ ] **Step 2: Read KpiCard.tsx and update colors**

Open `smax_frontend/components/modules/KpiCard.tsx`. Replace any hardcoded SMAX colors with ElevenLabs equivalents from the mapping table. If the component uses `smax-purple` as a Tailwind class, update to `smax-purple` (already mapped in Task 3 — no change needed for Tailwind class names).

- [ ] **Step 3: Check dashboard layout.tsx**

Open `smax_frontend/app/dashboard/layout.tsx`. Update any hardcoded `background-color`, `border-color`, or `color` inline styles using the mapping table.

- [ ] **Step 4: Verify TypeScript compiles**

Run: `cd smax_frontend && npx tsc --noEmit`
Expected: 0 errors.

- [ ] **Step 5: Visual check of dashboard**

Navigate to http://localhost:3000/dashboard (after login).
Expected: Pure black background, sidebar using `#C47DE5` purple, cards with `#1A1A1A` background and `#292929` borders, text in white/`#A0A0A0`, Geist font throughout.

- [ ] **Step 6: Commit**

```bash
cd smax_frontend && git add app/dashboard/ components/modules/KpiCard.tsx && git commit -m "style: ElevenLabs palette applied to dashboard and KPI cards"
```

---

## Self-Review

### Spec Coverage

| Spec requirement                                      | Covered by                                         |
| ----------------------------------------------------- | -------------------------------------------------- |
| Black`#000000` background                           | Task 1 (`:root` CSS var), Task 7 (login)         |
| Neutral gray palette (N50–N950)                      | Task 3 (Tailwind tokens)                           |
| Purple`#C47DE5` accent                              | Task 1 (CSS var), Task 6 (Sidebar), Task 7 (login) |
| Gradient`#C47DE5 → #D65CC8 → #F36F1C`             | Task 4 (button`gradient` variant)                |
| Geist font                                            | Task 2                                             |
| Heading: bold,`-0.04em` tracking, tight line-height | Task 1 (CSS base layer), Task 7                    |
| Body text`#A0A0A0`                                  | Task 1 (CSS var`--muted-foreground`)             |
| Pill-shaped buttons (`border-radius: 999px`)        | Task 4 (`rounded-full` on button)                |
| White primary button / gradient accent button         | Task 4                                             |
| Spacious cards with`#292929` borders                | Task 5                                             |
| Purple focus ring on inputs                           | Task 5                                             |

### Placeholder Scan

No TBD, TODO, or "similar to" references. All code blocks are complete.

### Type Consistency

- `buttonVariants` in Task 4 uses `variant: "gradient"` — referenced the same way in Task 7 (`variant="gradient"`). Consistent.
- Color values in Task 6 (Sidebar) match those defined in Task 1 (CSS vars). Consistent.
