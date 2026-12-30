import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import type { MasteryStatus } from "../../api/curriculum";
import { UnifiedProse } from "../kit/UnifiedProse";
import { ButtonLink, chatLink, QueryState, reveal, useAction, useRead } from "./ui";

export type StudyNoteSummary = {
  id: number;
  title: string;
  updated_at: string;
  kind?: "session_note" | "curriculum" | string;
  order_no?: number | null;
  mastery_status?: MasteryStatus;
  last_study_session_id?: number | null;
  source_repo?: string | null;
  has_personal_notes?: boolean;
};
type StudyNote = StudyNoteSummary & {
  version_id: number;
  body: string;
  sources?: { message_id?: number; quote?: string }[];
  versions?: { id: number; conflict?: boolean }[];
};
type NoteDraft = { title: string; body: string; version: number };

function noteSources(note?: StudyNote) {
  const numbers = new Map<number, number>();
  for (const { message_id } of note?.sources ?? []) {
    if (message_id && !numbers.has(message_id)) numbers.set(message_id, numbers.size + 1);
  }
  const body = note?.body.replace(/\[(?:消息|Message) (\d+)\]/g, (token, id) => {
    const n = numbers.get(Number(id));
    return n ? `[来源 ${n}]` : token;
  });
  return { body: body ?? "", numbers };
}

export function NoteEditor({
  id,
  onSaved,
  onClose,
}: {
  id: number;
  onSaved: () => void;
  onClose: () => void;
}) {
  const path = "/study/notes/" + id;
  const resource = useRead<StudyNote>(path);
  const [draft, setDraft] = useState<NoteDraft>();
  const [versionId, setVersionId] = useState<number>();
  const revision = useRead<StudyNote>(versionId ? `${path}/versions/${versionId}` : null);
  const [notice, setNotice] = useState("");
  const action = useAction();
  const note = resource.data;
  const viewing = versionId ? revision.data : note;
  const { body, numbers } = noteSources(viewing);
  const panel = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!note?.id || !panel.current) return;
    const frame = requestAnimationFrame(() => panel.current?.scrollIntoView({ block: "start" }));
    return () => cancelAnimationFrame(frame);
  }, [note?.id]);

  return (
    <section className="ial-open cp-note-editor" ref={panel} aria-label="笔记详情">
      <div className="ial-toolbar">
        <h3>{note?.title ?? "笔记详情"}</h3>
        <span className="ial-spacer" />
        <button className="ial-button" onClick={onClose} disabled={action.busy}>
          关闭笔记
        </button>
      </div>
      <QueryState {...resource} retry={resource.reload} />
      {note && (
        <>
          {(note.versions?.length ?? 0) > 1 && (
            <label className="ial-version">
              查看版本
              <select
                value={versionId ?? ""}
                onChange={(event) => setVersionId(Number(event.target.value) || undefined)}
              >
                <option value="">当前版本</option>
                {note.versions?.map((version, index, all) =>
                  version.id === note.version_id ? null : (
                    <option key={version.id} value={version.id}>
                      版本 {all.length - index}
                      {version.conflict ? "（冲突副本）" : ""}
                    </option>
                  ),
                )}
              </select>
            </label>
          )}
          {versionId && <QueryState {...revision} retry={revision.reload} />}
          {viewing && (
            <div className="ial-inset cp-study-note-prose">
              <UnifiedProse text={body} allowLinks={false} />
              {!!viewing.sources?.length && (
                <details>
                  <summary>原始摘录</summary>
                  {viewing.sources.map((source, index) => (
                    <blockquote key={index}>
                      {source.message_id && numbers.has(source.message_id) && (
                        <strong>来源 {numbers.get(source.message_id)} · </strong>
                      )}
                      {source.quote}
                    </blockquote>
                  ))}
                </details>
              )}
            </div>
          )}
          {draft ? (
            <form
              className="ial-form ial-inset"
              ref={reveal}
              onSubmit={(event) => {
                event.preventDefault();
                if (!draft.title.trim() || !draft.body.trim() || draft.version !== note.version_id)
                  return;
                void action.run(async () => {
                  try {
                    await api.patch(path, {
                      expected_version_id: draft.version,
                      title: draft.title,
                      body: draft.body === body ? note.body : draft.body,
                    });
                  } catch (error) {
                    resource.reload();
                    throw error;
                  }
                  setDraft(undefined);
                  resource.reload();
                  onSaved();
                  setNotice("笔记已保存。");
                });
              }}
            >
              <label>
                标题
                <input
                  required
                  maxLength={160}
                  value={draft.title}
                  onChange={(event) => setDraft({ ...draft, title: event.target.value })}
                />
              </label>
              <label>
                笔记正文
                <textarea
                  aria-label="笔记正文"
                  required
                  maxLength={80000}
                  rows={10}
                  value={draft.body}
                  onChange={(event) => setDraft({ ...draft, body: event.target.value })}
                />
              </label>
              {draft.version !== note.version_id && (
                <p role="alert">已有新版本。请对照上方正文，确认后可沿用草稿保存到最新版本。</p>
              )}
              <div className="ial-actions">
                <button
                  className="ial-button ial-primary"
                  disabled={
                    action.busy ||
                    !draft.title.trim() ||
                    !draft.body.trim() ||
                    draft.version !== note.version_id
                  }
                >
                  保存笔记
                </button>
                {draft.version !== note.version_id && (
                  <button
                    className="ial-button"
                    type="button"
                    onClick={() => setDraft({ ...draft, version: note.version_id })}
                  >
                    沿用草稿
                  </button>
                )}
                <button
                  className="ial-button"
                  type="button"
                  disabled={action.busy}
                  onClick={() => setDraft(undefined)}
                >
                  取消编辑
                </button>
              </div>
            </form>
          ) : (
            !versionId && (
              <div className="ial-actions">
                <button
                  className="ial-button"
                  onClick={() => {
                    setNotice("");
                    setDraft({ title: note.title, body, version: note.version_id });
                  }}
                >
                  编辑笔记
                </button>
                <ButtonLink to={chatLink("review", note.title)}>在聊天中复习</ButtonLink>
              </div>
            )
          )}
        </>
      )}
      <QueryState error={action.error} />
      {notice && <p role="status">{notice}</p>}
    </section>
  );
}
