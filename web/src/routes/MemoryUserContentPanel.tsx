import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, FileSearch, FolderCog, Import, Search } from "lucide-react";
import { useEffect, useId, useMemo, useState } from "react";

import {
  fetchUserMarkdownSpacePage,
  importUserMarkdownSpace,
  listUserMarkdownSpacePages,
  listUserMarkdownSpaces,
  previewUserMarkdownSpaceImport,
  searchUserMarkdownSpaces,
} from "../api/userContent";
import { queryKeys } from "../api/queryKeys";
import type {
  UserMarkdownPageSummary,
  UserMarkdownSearchResult,
  UserMarkdownSpaceImportPayload,
  UserMarkdownSpaceImportPreviewPayload,
  UserMarkdownSpaceCounts,
  UserMarkdownSpaceListPayload,
  UserMarkdownSpacePageListPayload,
  UserMarkdownSpacePagePayload,
  UserMarkdownSpaceSearchPayload,
  UserMarkdownSpaceSummary,
} from "../api/types";
import { VButton, VNativeButton, VNativeInput, VStateSurface, VStringSelect } from "../components/vui";
import { useShellI18n } from "../i18n/useShellI18n";
import styles from "./MemoryUserContentPanel.styles";
import { ProgressiveRegionSkeleton } from "./shared/ProgressiveRegionSkeleton";

export interface MemoryUserContentPanelProps {
  defaultUserId?: string;
}

type NormalizedSpaceSummary = UserMarkdownSpaceSummary & {
  userId: string;
  sourceRef: Record<string, unknown>;
  counts: UserMarkdownSpaceCounts;
};

function errorText(error: unknown) {
  if (error instanceof Error) {
    return error.message;
  }
  return error ? String(error) : "";
}

function normalizeSpaceSummary(space: UserMarkdownSpaceSummary): NormalizedSpaceSummary {
  const rawPageCount = Number(space.pageCount ?? 0);
  const rawCounts = space.counts as unknown;
  const countsRecord = rawCounts && typeof rawCounts === "object" ? rawCounts as Record<string, unknown> : null;
  const counts = countsRecord
    ? {
      markdownFileCount: Number(countsRecord.markdownFileCount ?? rawPageCount),
      pageCount: Number(countsRecord.pageCount ?? rawPageCount),
      linkCount: Number(countsRecord.linkCount ?? 0),
      taskCount: Number(countsRecord.taskCount ?? 0),
      tagCount: Number(countsRecord.tagCount ?? 0),
    }
    : {
      markdownFileCount: rawPageCount,
      pageCount: rawPageCount,
      linkCount: 0,
      taskCount: 0,
      tagCount: 0,
    };
  return {
    spaceId: String(space.spaceId ?? ""),
    spaceName: String(space.spaceName ?? ""),
    userId: String(space.userId ?? "default"),
    canonicalPagesRoot: String(space.canonicalPagesRoot ?? ""),
    indexRoot: String(space.indexRoot ?? ""),
    sourceRef: (space.sourceRef && typeof space.sourceRef === "object" ? space.sourceRef : {}) as Record<string, unknown>,
    counts,
    updatedAt: String(space.updatedAt ?? ""),
    pageCount: rawPageCount || counts.pageCount,
  };
}

function pageContent(payload?: UserMarkdownSpacePagePayload) {
  if (!payload) {
    return "";
  }
  if (payload.content) {
    return payload.content;
  }
  return payload.page?.content ?? "";
}

function sourceRefPreview(sourceRef?: Record<string, unknown>) {
  if (!sourceRef) {
    return "";
  }
  const path = typeof sourceRef.path === "string" ? sourceRef.path : "";
  const sha256 = typeof sourceRef.sha256 === "string" ? sourceRef.sha256 : "";
  return [path, sha256].filter(Boolean).join(" | ");
}

export function MemoryUserContentPanel({ defaultUserId = "default" }: MemoryUserContentPanelProps) {
  const { lang } = useShellI18n();
  const isZh = lang === "zh";
  const queryClient = useQueryClient();
  const userId = String(defaultUserId || "default").trim() || "default";
  const contentPanelId = useId();
  const [contentExpanded, setContentExpanded] = useState(false);
  const [sourcePath, setSourcePath] = useState("");
  const [spaceName, setSpaceName] = useState("");
  const [selectedSpaceId, setSelectedSpaceId] = useState("");
  const [selectedPageId, setSelectedPageId] = useState("");
  const [searchQuery, setSearchQuery] = useState("");
  const [tagFilter, setTagFilter] = useState("");

  const spacesQuery = useQuery({
    queryKey: queryKeys.userMarkdownSpaces(userId),
    queryFn: () => listUserMarkdownSpaces<UserMarkdownSpaceListPayload>(userId),
  });

  const spaces = useMemo(
    () => (spacesQuery.data?.spaces ?? []).map((space) => normalizeSpaceSummary(space)),
    [spacesQuery.data?.spaces],
  );

  useEffect(() => {
    if (!spaces.length) {
      setSelectedSpaceId("");
      return;
    }
    if (!selectedSpaceId || !spaces.some((space) => space.spaceId === selectedSpaceId)) {
      setSelectedSpaceId(spaces[0]?.spaceId ?? "");
    }
  }, [selectedSpaceId, spaces]);

  const pagesQuery = useQuery({
    enabled: contentExpanded && Boolean(selectedSpaceId),
    queryKey: queryKeys.userMarkdownSpacePages(userId, selectedSpaceId, searchQuery, tagFilter),
    queryFn: () =>
      listUserMarkdownSpacePages<UserMarkdownSpacePageListPayload>(selectedSpaceId, {
        userId,
        query: searchQuery,
        tag: tagFilter,
      }),
  });

  const pages = pagesQuery.data?.pages ?? [];

  useEffect(() => {
    if (!pages.length) {
      setSelectedPageId("");
      return;
    }
    if (!selectedPageId || !pages.some((page) => page.pageId === selectedPageId)) {
      setSelectedPageId(pages[0]?.pageId ?? "");
    }
  }, [pages, selectedPageId]);

  const pageQuery = useQuery({
    enabled: contentExpanded && Boolean(selectedSpaceId && selectedPageId),
    queryKey: queryKeys.userMarkdownSpacePage(userId, selectedSpaceId, selectedPageId),
    queryFn: () =>
      fetchUserMarkdownSpacePage<UserMarkdownSpacePagePayload>(selectedSpaceId, selectedPageId, {
        userId,
      }),
  });

  const searchResultsQuery = useQuery({
    enabled: contentExpanded && Boolean(searchQuery.trim()),
    queryKey: queryKeys.userMarkdownSpaceSearch(userId, searchQuery, selectedSpaceId, 10),
    queryFn: () =>
      searchUserMarkdownSpaces<UserMarkdownSpaceSearchPayload>({
        userId,
        query: searchQuery,
        spaceId: selectedSpaceId,
        limit: 10,
      }),
  });

  const previewMutation = useMutation({
    mutationFn: () =>
      previewUserMarkdownSpaceImport<UserMarkdownSpaceImportPreviewPayload>({
        sourcePath,
        userId,
      }),
  });

  const importMutation = useMutation({
    mutationFn: () =>
      importUserMarkdownSpace<UserMarkdownSpaceImportPayload>({
        sourcePath,
        spaceName,
        userId,
      }),
    onSuccess: async (payload) => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.userMarkdownSpaces(userId) });
      setSelectedSpaceId(payload.space.spaceId);
      setSelectedPageId("");
      if (!spaceName.trim()) {
        setSpaceName(payload.space.spaceName);
      }
    },
  });

  const selectedSpace = useMemo(
    () => spaces.find((space) => space.spaceId === selectedSpaceId) ?? null,
    [selectedSpaceId, spaces],
  );
  const preview = previewMutation.data;
  const selectedPagePayload = pageQuery.data;
  const selectedPageContent = pageContent(selectedPagePayload);
  const visibleTags = useMemo(() => {
    const tagSet = new Set<string>();
    for (const page of pages) {
      for (const tag of page.tags ?? []) {
        if (tag) {
          tagSet.add(tag);
        }
      }
    }
    return Array.from(tagSet).sort((left, right) => left.localeCompare(right));
  }, [pages]);

  return (
    <section className={styles.root}>
      <div className={styles.header}>
        <div>
          <p className={styles.panelEyebrow}>User Markdown</p>
          <h2>用户内容</h2>
        </div>
        <div className={styles.headerActions}>
          <span className={styles.badge}>{spacesQuery.data?.summary.spaceCount ?? spaces.length}</span>
          <VNativeButton
            type="button"
            className={styles.contentToggle}
            aria-controls={contentPanelId}
            aria-expanded={contentExpanded}
            data-testid="memory-user-content-toggle"
            onClick={() => setContentExpanded((current) => !current)}
          >
            {contentExpanded ? "收起" : "展开"}
            <ChevronDown
              aria-hidden="true"
              size={14}
              className={contentExpanded ? styles.contentToggleIconExpanded : styles.contentToggleIcon}
            />
          </VNativeButton>
        </div>
      </div>

      <div id={contentPanelId} hidden={!contentExpanded} className={contentExpanded ? styles.content : undefined}>
      <div className={styles.toolbar}>
        <section className={styles.panel}>
          <div className={styles.panelHeader}>
            <strong>导入托管副本</strong>
            <span className={styles.badge}>{userId}</span>
          </div>
          <div className={styles.formRow}>
            <label>
              <span>来源目录</span>
              <VNativeInput value={sourcePath} onChange={(event) => setSourcePath(event.target.value)} placeholder="C:\\notes\\project" />
            </label>
            <label>
              <span>空间名</span>
              <VNativeInput value={spaceName} onChange={(event) => setSpaceName(event.target.value)} placeholder={isZh ? "自动取目录名" : "Auto from folder name"} />
            </label>
            <div className={styles.actionRow}>
              <VButton
                type="button"
                icon={<FileSearch size={16} />}
                onPress={() => previewMutation.mutate()}
                isDisabled={!sourcePath.trim() || previewMutation.isPending}
              >
                预检
              </VButton>
              <VButton
                type="button"
                variant="primary"
                icon={<Import size={16} />}
                onPress={() => importMutation.mutate()}
                isDisabled={!sourcePath.trim() || importMutation.isPending}
              >
                导入
              </VButton>
            </div>
          </div>
          {previewMutation.error ? <div className={styles.error}>{errorText(previewMutation.error)}</div> : null}
          {importMutation.error ? <div className={styles.error}>{errorText(importMutation.error)}</div> : null}
          {preview ? (
            <>
              <div className={styles.actionRow}>
                <span className={styles.badge}>{preview.summary.markdownFileCount} pages</span>
                <span className={styles.badge}>{preview.summary.wikilinkCount} links</span>
                <span className={styles.badge}>{preview.summary.taskCount} tasks</span>
                <span className={styles.badge}>{preview.summary.tagCount} tags</span>
              </div>
              <div className={styles.metaWrap}>{preview.source.managedRoot}</div>
              <div className={styles.previewList}>
                {(preview.pages ?? []).slice(0, 6).map((page) => (
                  <div key={`${page.relativePath}:${page.title}`}>
                    <strong>{page.title}</strong>
                    <div className={styles.metaWrap}>{page.relativePath}</div>
                  </div>
                ))}
                {preview.ignoredFiles.length ? (
                  <div className={styles.metaWrap}>ignored: {preview.ignoredFiles.slice(0, 3).map((row) => row.relativePath).join(", ")}</div>
                ) : null}
              </div>
            </>
          ) : null}
        </section>

        <section className={styles.panel}>
          <div className={styles.panelHeader}>
            <strong>浏览与检索</strong>
            <span className={styles.badge}>{pagesQuery.data?.summary.pageCount ?? 0}</span>
          </div>
          <div className={styles.formRow}>
            <label>
              <span>搜索</span>
              <VNativeInput value={searchQuery} onChange={(event) => setSearchQuery(event.target.value)} placeholder={isZh ? "标题、路径、正文检索" : "Search title, path, or content"} />
            </label>
            <label>
              <span>标签</span>
              <VStringSelect
                ariaLabel={isZh ? "标签筛选" : "Tag filter"}
                value={tagFilter}
                onValueChange={setTagFilter}
                options={[
                  { value: "", label: "全部" },
                  ...visibleTags.map((tag) => ({ value: tag, label: tag })),
                ]}
              />
            </label>
            <div className={styles.actionRow}>
              <span className={styles.badge}>{searchResultsQuery.data?.summary.resultCount ?? 0} hits</span>
              <span className={styles.badge}>{selectedSpace ? selectedSpace.counts.pageCount : 0} pages</span>
            </div>
          </div>
          {spacesQuery.error ? <div className={styles.error}>{errorText(spacesQuery.error)}</div> : null}
          {pagesQuery.error ? <div className={styles.error}>{errorText(pagesQuery.error)}</div> : null}
          {selectedSpace ? (
            <>
              <div className={styles.metaWrap}>{selectedSpace.canonicalPagesRoot}</div>
              <div className={styles.code}>{sourceRefPreview(selectedSpace.sourceRef) || "sourceRef unavailable"}</div>
            </>
          ) : (
            <div className={styles.emptyState}>还没有可浏览的托管 Markdown 空间。</div>
          )}
        </section>
      </div>

      <div className={styles.body}>
        <section className={styles.panel}>
          <div className={styles.panelHeader}>
            <strong>空间</strong>
            <span className={styles.badge}>{spaces.length}</span>
          </div>
          <div className={styles.list}>
            {spaces.map((space) => (
              <VButton
                key={space.spaceId}
                type="button"
                className={`${styles.listButton} ${space.spaceId === selectedSpaceId ? styles.listButtonActive : ""}`.trim()}
                onPress={() => {
                  setSelectedSpaceId(space.spaceId);
                  setSelectedPageId("");
                }}
              >
                <strong>{space.spaceName || space.spaceId}</strong>
                <span className={styles.metaWrap}>{space.canonicalPagesRoot}</span>
                <div className={styles.actionRow}>
                  <span className={styles.badge}>{space.counts.pageCount} pages</span>
                  <span className={styles.badge}>{space.counts.taskCount} tasks</span>
                </div>
              </VButton>
            ))}
            {!spaces.length ? <div className={styles.emptyState}>导入后，这里会显示受管空间。</div> : null}
          </div>
        </section>

        <section className={styles.panel}>
          <div className={styles.panelHeader}>
            <strong>页面</strong>
            <span className={styles.badge}>{pages.length}</span>
          </div>
          <div className={styles.list}>
            {pages.map((page) => (
              <VButton
                key={page.pageId}
                type="button"
                className={`${styles.listButton} ${page.pageId === selectedPageId ? styles.listButtonActive : ""}`.trim()}
                onPress={() => setSelectedPageId(page.pageId)}
              >
                <strong>{page.title}</strong>
                <span className={styles.metaWrap}>{page.relativePath}</span>
                <div className={styles.actionRow}>
                  <span className={styles.badge}>{page.tags.length} tags</span>
                  <span className={styles.badge}>{page.taskCounts.total} tasks</span>
                </div>
              </VButton>
            ))}
            {!pages.length ? <div className={styles.emptyState}>当前筛选下没有页面。</div> : null}
          </div>
        </section>

        <section className={styles.panel}>
          <div className={styles.panelHeader}>
            <strong>页面内容与检索结果</strong>
            <div className={styles.actionRow}>
              <span className={styles.badge}>{pageQuery.data?.page?.title ? "selected" : "idle"}</span>
              <span className={styles.badge}>{searchResultsQuery.data?.results.length ?? 0}</span>
            </div>
          </div>
          <section className={styles.selectedPage}>
            {selectedPagePayload?.page ? (
              <>
                <div className={styles.header}>
                  <div>
                    <strong>{selectedPagePayload.page.title}</strong>
                    <div className={styles.metaWrap}>{selectedPagePayload.page.relativePath}</div>
                  </div>
                  <div className={styles.actionRow}>
                    <span className={styles.badge}>{selectedPagePayload.page.tags.length} tags</span>
                    <span className={styles.badge}>{selectedPagePayload.page.taskCounts.total} tasks</span>
                  </div>
                </div>
                <div className={styles.pre}>{selectedPageContent || "No content."}</div>
              </>
            ) : pageQuery.isFetching ? (
              <ProgressiveRegionSkeleton variant="detail" label="正在读取页面" />
            ) : (
              <VStateSurface fill tone="empty" title={isZh ? "未选择页面" : "No page selected"}>
                选择页面后会在这里显示托管副本正文。
              </VStateSurface>
            )}
            {pageQuery.error ? <div className={styles.error}>{errorText(pageQuery.error)}</div> : null}
          </section>
          <div className={styles.resultList}>
            {(searchResultsQuery.data?.results ?? []).map((result: UserMarkdownSearchResult) => (
              <VButton
                key={result.resultId}
                type="button"
                className={styles.listButton}
                onPress={() => {
                  setSelectedSpaceId(result.spaceId);
                  setSelectedPageId(result.pageId);
                }}
              >
                <div className={styles.header}>
                  <strong>{result.title}</strong>
                  <span className={styles.badge}>#{result.rank}</span>
                </div>
                <span className={styles.metaWrap}>{result.spaceName} · {result.pageRelativePath}</span>
                <span>{result.excerpt}</span>
              </VButton>
            ))}
            {searchQuery.trim() && !searchResultsQuery.isPending && !(searchResultsQuery.data?.results.length ?? 0) ? (
              <div className={styles.emptyState}>
                <Search size={18} />
                没有命中当前检索词。
              </div>
            ) : null}
            {!searchQuery.trim() ? (
              <div className={styles.emptyState}>
                <FolderCog size={18} />
                输入检索词后，这里会显示 Agent 可只读引用的命中页面。
              </div>
            ) : null}
          </div>
        </section>
      </div>
      </div>
    </section>
  );
}
