/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  // 关闭 preflight：现有 124KB 手写 CSS 依赖浏览器默认样式，不能被 Tailwind 基线冲掉。
  corePlugins: { preflight: false },
  darkMode: ["class", '[data-theme="dark"]'],
  theme: {
    extend: {
      // 颜色一律指向 L0 令牌，禁止在组件里写裸色值。
      colors: {
        canvas: "var(--bg)",
        surface: "var(--surface)",
        "surface-raised": "var(--surface-raised)",
        "surface-subtle": "var(--surface-subtle)",
        input: "var(--input)",
        border: "var(--border)",
        "border-strong": "var(--border-strong)",
        title: "var(--title)",
        text: "var(--text)",
        muted: "var(--muted)",
        "muted-strong": "var(--muted-strong)",
        accent: "var(--accent)",
        "accent-hover": "var(--accent-hover)",
        "accent-ink": "var(--accent-ink)",
        "accent-soft": "var(--accent-soft)",
        "accent-border": "var(--accent-border)",
        safe: "var(--safe)",
        warning: "var(--warning)",
        danger: "var(--danger)",
      },
      borderRadius: {
        control: "var(--r-control)",
        button: "var(--r-button)",
        card: "var(--r-card)",
        tag: "var(--r-tag)",
        panel: "var(--r-panel)",
      },
      spacing: {
        s1: "var(--s-1)",
        s2: "var(--s-2)",
        s3: "var(--s-3)",
        s4: "var(--s-4)",
        s5: "var(--s-5)",
        s6: "var(--s-6)",
        s7: "var(--s-7)",
      },
      transitionDuration: {
        fast: "var(--motion-fast)",
        base: "var(--motion-base)",
        slow: "var(--motion-slow)",
      },
      transitionTimingFunction: {
        out: "var(--ease-out)",
        spring: "var(--ease-spring)",
      },
    },
  },
  plugins: [],
};
