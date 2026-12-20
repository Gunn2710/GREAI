import { Monitor, Moon, Sun } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { ACCENT_LABEL, ACCENTS, THEME_LABEL, THEMES, useAccent, useTheme, type Accent, type Theme } from '../lib/theme'

const ICON = { light: Sun, dark: Moon, system: Monitor }

/** Header button: each click moves Light → Dark → System. */
export function ThemeToggle() {
  const [theme, setTheme] = useTheme()
  const next = THEMES[(THEMES.indexOf(theme) + 1) % THEMES.length]
  const Icon = ICON[theme]
  return (
    <Button
      variant="ghost"
      size="icon-sm"
      className="size-10 sm:size-8"
      onClick={() => setTheme(next)}
      title={`Theme: ${THEME_LABEL[theme]} (click for ${THEME_LABEL[next]})`}
      aria-label={`Theme: ${THEME_LABEL[theme]}. Switch to ${THEME_LABEL[next]}`}
    >
      <Icon />
    </Button>
  )
}

/** Light / Dark / System side by side, for the Settings page. */
export function ThemePicker() {
  const [theme, setTheme] = useTheme()
  return (
    <Tabs value={theme} onValueChange={(v) => setTheme(v as Theme)}>
      <TabsList
        className="group-data-[orientation=horizontal]/tabs:h-12 sm:group-data-[orientation=horizontal]/tabs:h-9"
        aria-label="Theme"
      >
        {THEMES.map((t) => {
          const Icon = ICON[t]
          return (
            <TabsTrigger key={t} value={t} className="px-3">
              <Icon />
              {THEME_LABEL[t]}
            </TabsTrigger>
          )
        })}
      </TabsList>
    </Tabs>
  )
}

/** Purple / Blue / Orange, each with a dot of its color, for the Settings page. */
export function AccentPicker() {
  const [accent, setAccent] = useAccent()
  return (
    <Tabs value={accent} onValueChange={(v) => setAccent(v as Accent)}>
      <TabsList
        className="group-data-[orientation=horizontal]/tabs:h-12 sm:group-data-[orientation=horizontal]/tabs:h-9"
        aria-label="Accent color"
      >
        {ACCENTS.map((a) => (
          <TabsTrigger key={a} value={a} className="px-3">
            {/* data-accent gives the dot that accent's hue, whatever the page's accent is. */}
            <span
              data-accent={a}
              aria-hidden
              className="size-2.5 rounded-full bg-[oklch(var(--brand-l)_var(--brand-c)_var(--hue))]"
            />
            {ACCENT_LABEL[a]}
          </TabsTrigger>
        ))}
      </TabsList>
    </Tabs>
  )
}
