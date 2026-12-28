import shared from "./kagglePanels.styles";

const styles = {
  ...shared,
  content: "mx-auto grid w-full max-w-5xl min-w-0 content-start gap-3 p-3",
  openProject: "grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2",
} as const;

export default styles;
