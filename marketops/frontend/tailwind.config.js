/** Colors are CSS custom properties (src/index.css): one place to change the theme. */
const v = (name) => `rgb(var(--${name}) / <alpha-value>)`;
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        page: v("page"), surface: v("surface"), raised: v("raised"), line: v("line"), axis: v("axis"),
        ink: v("ink"), muted: v("muted"), faint: v("faint"), accent: v("accent"),
        good: v("good"), warn: v("warn"), serious: v("serious"), critical: v("critical"), up: v("up"),
      },
      fontFamily: { sans: ["system-ui", "-apple-system", "Segoe UI", "sans-serif"] },
    },
  },
  plugins: [],
};
