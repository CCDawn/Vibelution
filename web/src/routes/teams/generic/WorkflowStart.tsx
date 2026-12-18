import styles from "./WorkflowStart.styles";
import { ArrowRight, FileText, LayoutTemplate, Plus } from "lucide-react";
import { type ReactNode } from "react";
import { VButton, VSkeleton } from "../../../components/vui";
import { KIND_LABEL } from "./workflowModel";
import { workflowTemplatePreviews } from "./workflowTemplates";

function LoadingText({ loading, children }: { loading: boolean; children: ReactNode }) {
  return loading ? <span className={styles.loadingText}><span className={styles.loadingMeasure}>{children}</span><VSkeleton className={styles.loadingBar}/></span> : children;
}

export function WorkflowStart({ onCreate, onTemplate, loading = false, lang = "zh" }: { onCreate: () => void; onTemplate: (id: string) => void; loading?: boolean; lang?: "zh" | "en" }) {
  const text = (children: ReactNode) => <LoadingText loading={loading}>{children}</LoadingText>;
  return <div data-team-workspace-start data-team-loading-content={loading || undefined} aria-hidden={loading || undefined} inert={loading || undefined} className={[styles.canvas, loading && styles.loadingIcons].filter(Boolean).join(" ")}>
    <section className={styles.content}>
      <header className={styles.header}>
        <div>
          <h2 className={styles.title}>{text("从一个流程开始协作")}</h2>
          <p className={styles.hint}>{text("选择模板后，可以调整步骤和负责人。")}</p>
        </div>
        <VButton icon={<Plus size={15}/>} isDisabled={loading} onClick={onCreate} title={lang === "zh" ? "从空白开始" : "Start from blank"}>{text("创建流程")}</VButton>
      </header>
      <h3 className={styles.srOnly}>流程模板</h3>
      <div className={styles.templates}>
        {workflowTemplatePreviews.map(item => <article key={item.id} className={styles.card}>
          <div className={styles.heading}>
            <span className={styles.icon}>{item.id === "document" ? <FileText size={18}/> : <LayoutTemplate size={18}/>}</span>
            <h4 className={styles.name}>{text(item.name)}</h4>
            <span className={styles.count}>{text(`${item.stepCount} 个步骤`)}</span>
          </div>
          <p className={styles.description}>{text(item.description)}</p>
          <ol className={styles.steps}>
            {item.steps.map(({ label, kind }, index) => <li key={label} className={styles.step}>
              <span className={styles.number}>{text(String(index + 1).padStart(2, "0"))}</span>
              <span>{text(label)}</span>
              <span className={kind === "human" ? styles.checkpoint : styles.kind}>{text(KIND_LABEL[kind])}</span>
            </li>)}
          </ol>
          <VButton variant={loading ? "secondary" : "primary"} className={styles.action} isDisabled={loading}
            trailingIcon={<ArrowRight size={14}/>} onClick={() => onTemplate(item.id)}>{text("使用模板")}</VButton>
        </article>)}
      </div>
    </section>
  </div>;
}
