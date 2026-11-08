import { FetchJsonHttpError } from "../../api/client";
import { describe, expect, it } from "vitest";

import {
  presentResearchWorkflowError,
  isResearchRequestFailure,
  researchWorkflowErrorInlineText,
} from "./researchWorkflowErrorModel";

describe("presentResearchWorkflowError", () => {
  it("translates every unmet prerequisite without losing the distinct causes", () => {
    const result = presentResearchWorkflowError("自动推进未就绪：knowledge_package_not_materialized; hypothesis_round_unconverged; template_baseline_missing");
    expect(result.bodyZh).toContain("知识包尚未形成");
    expect(result.bodyZh).toContain("讨论尚未收敛");
    expect(result.bodyZh).toContain("缺少研究模板基线");
    expect(result.bodyZh).not.toContain("_missing");
    expect(result.recommendedAction).toBe("none");
  });
  it("maps cascade reset recommendation for downstream experiment blocks", () => {
    const presented = presentResearchWorkflowError(
      "本项目已有实验设计或迭代产物，资料批次保留供审计，无法仅清空资料后重开。请使用「连同实验与迭代一起清空」。",
    );
    expect(presented.recommendedAction).toBe("reset_progress_cascade");
    expect(presented.titleZh).toContain("仅清资料");
  });

  it("maps wait recommendation while search is running", () => {
    const presented = presentResearchWorkflowError(
      "The current project's source search is still running. Wait for it to finish before clearing this project.",
    );
    expect(presented.recommendedAction).toBe("wait_for_search");
  });

  it("falls back to raw message for unknown errors", () => {
    const presented = presentResearchWorkflowError("Something custom failed");
    expect(presented.bodyZh).toBe("Something custom failed");
    expect(presented.recommendedAction).toBe("none");
  });
});

describe("researchWorkflowErrorInlineText", () => {
  it("combines productized title and guidance for known failures", () => {
    const text = researchWorkflowErrorInlineText(
      "The current project's source search is still running. Wait for it to finish before clearing this project.",
    );
    expect(text).toContain("资料搜索仍在进行");
    expect(text).toContain("请等待当前批次搜索结束后再清空或重开");
  });

  it("keeps raw technical messages out of the inline flow for unknown failures", () => {
    const text = researchWorkflowErrorInlineText("TypeError: Cannot read properties of undefined");
    expect(text).toBe("操作未完成");
    expect(text).not.toContain("TypeError");
  });

  it("renders the generic title for empty input", () => {
    expect(researchWorkflowErrorInlineText("")).toBe("操作未完成");
    expect(researchWorkflowErrorInlineText(null)).toBe("操作未完成");
  });
});

describe("research request failures", () => {
  it("separates unavailable requests from validation and workflow conflicts", () => {
    expect(isResearchRequestFailure(new TypeError("Failed to fetch"))).toBe(true);
    for (const status of [401, 403, 500, 503]) {
      expect(isResearchRequestFailure(new FetchJsonHttpError("unavailable", { status }))).toBe(true);
    }
    for (const status of [400, 409, 422]) {
      expect(isResearchRequestFailure(new FetchJsonHttpError("field or workflow rejection", { status }))).toBe(false);
    }
    expect(isResearchRequestFailure(new Error("evidence_relation_graph is required"))).toBe(false);
    expect(isResearchRequestFailure(Object.assign(new Error("cancelled"), { name: "AbortError" }))).toBe(false);
  });
});
