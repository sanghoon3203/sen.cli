/** @type {import('tailwindcss').Config} */
module.exports = {
  darkMode: ["class"],
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        border: "hsl(var(--border))",
        background: "hsl(var(--background))",
        foreground: "hsl(var(--foreground))",
        surface: "hsl(var(--surface))",
        subtle: "hsl(var(--subtle))",
        muted: "hsl(var(--muted-foreground))",
        "muted-foreground": "hsl(var(--muted-foreground))",
        accent: "#EF6C2E",
        cool: "#0284C7",
      },
      fontFamily: {
        sans: [
          "Inter",
          "Pretendard",
          "Noto Sans JP",
          "Apple SD Gothic Neo",
          "Hiragino Sans",
          "system-ui",
          "sans-serif",
        ],
        mono: ["JetBrains Mono", "SFMono-Regular", "ui-monospace", "monospace"],
      },
    },
  },
  plugins: [],
};
