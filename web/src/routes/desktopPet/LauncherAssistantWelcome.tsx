import type { ReactNode } from "react";
import { Bot, FolderOpen, ListTodo, ArrowRight } from "lucide-react";
import { VButton } from "../../components/vui";
import styles from "./LauncherAssistantWelcome.styles";
export function LauncherAssistantWelcome({ lang, onPrompt, setup }: {
  lang: "zh" | "en";
  onPrompt: (text: string) => void;
  setup?: { state: string; title: string; hint: string; action: ReactNode };
}) {
  const zh=lang === "zh";
  const rootClass = setup ? [styles.root, styles.setupRoot].join(" ") : styles.root;
  const eyebrowClass = setup ? [styles.eyebrow, styles.setupEyebrow].join(" ") : styles.eyebrow;
  return <section className={rootClass} data-launcher-assistant-welcome={setup ? "setup" : "start"} aria-label={zh ? "开始与助理交流" : "Start a conversation"}>
    <span className={styles.mark}><Bot size={27}/></span><span className={eyebrowClass}>{zh ? "你的个人助理" : "Your personal assistant"}</span>
    {setup ? <div data-launcher-assistant-model-setup={setup.state} className={styles.setup}>
      <h2 className={[styles.heading, styles.setupHeading].join(" ")}>{setup.title}</h2>
      <p className={[styles.description, styles.setupDescription].join(" ")}>{setup.hint}</p>
      {setup.action}
    </div> : <>
    <h2 className={styles.heading}>{zh ? "今天，想一起做点什么？" : "What would you like to work on today?"}</h2>
    <p className={styles.description}>{zh ? "聊一个想法，安排一件事，或从手头的项目开始。" : "Explore an idea, plan a task, or pick up a project."}</p>
    <div className={styles.starters}>
      <VButton variant="ghost" contentLayout="plain" className={styles.starter} onClick={()=>onPrompt(zh ? "帮我梳理今天需要处理的事情。" : "Help me organize today's tasks.")}><ListTodo size={18}/><strong>{zh ? "梳理待办" : "Plan my tasks"}</strong><ArrowRight size={13}/><span className={styles.starterHint}>{zh ? "找到接下来最重要的一件事" : "Find the most important next step"}</span></VButton>
      <VButton variant="ghost" contentLayout="plain" className={styles.starter} onClick={()=>onPrompt(zh ? "帮我看看已连接项目的当前进展。" : "Show me the progress of the connected project.")}><FolderOpen size={18}/><strong>{zh ? "了解项目" : "Review a project"}</strong><ArrowRight size={13}/><span className={styles.starterHint}>{zh ? "看看进展，再决定下一步" : "Review progress and choose what comes next"}</span></VButton>
    </div></>}
  </section>;
}
