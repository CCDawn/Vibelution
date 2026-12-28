import shared from "./kagglePanels.styles";

const styles = {
  ...shared,
  content: "mx-auto grid w-full max-w-5xl min-w-0 content-start gap-3 p-3",
  projectBar: "grid min-w-0 gap-2 lg:grid-cols-[auto_minmax(0,1fr)] lg:gap-6",
  openProject: "grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2",
} as const;

export default styles;
