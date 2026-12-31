import { api } from "../../api/client";
import { sessionPath } from "./useConversation";

export interface SideThreadSummary {
  id: number;
  parent_session_id: number;
  title: string;
  status: "active" | "ended";
  anchor_message_id: number | null;
  anchor_role: "user" | "assistant";
  quoted_text: string;
  message_count: number;
  turn_count: number;
  is_generating: boolean;
  generating_stage?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PendingSideDraft {
  anchorMessageId: number | null;
  anchorRole: "user" | "assistant";
  quotedText: string;
}

export interface SideQuestionContextMeta {
  parent_session_id: number;
  anchor_message_id?: number | null;
  anchor_role?: "user" | "assistant";
  quoted_text: string;
  parent_context_snapshot?: Array<{
    id: number;
    role: string;
    excerpt: string;
  }>;
}

export const sideQuestionApi = {
  list(parentSessionId: number): Promise<{ items: SideThreadSummary[]; total: number }> {
    return api.get<{ items: SideThreadSummary[]; total: number }>(
      `${sessionPath(parentSessionId)}/side-threads`,
    );
  },

  create(
    parentSessionId: number,
    payload: {
      anchor_message_id?: number | null;
      quoted_text: string;
      title?: string | null;
    },
  ): Promise<SideThreadSummary> {
    const body: Record<string, unknown> = {
      quoted_text: payload.quoted_text.trim().slice(0, 1200),
    };
    if (payload.anchor_message_id && payload.anchor_message_id > 0) {
      body.anchor_message_id = payload.anchor_message_id;
    }
    if (payload.title && payload.title.trim()) {
      body.title = payload.title.trim().slice(0, 160);
    }
    return api.post<SideThreadSummary>(`${sessionPath(parentSessionId)}/side-threads`, body);
  },

  remove(
    parentSessionId: number,
    sideSessionId: number,
  ): Promise<{ id: number; parent_session_id: number }> {
    return api.del<{ id: number; parent_session_id: number }>(
      `${sessionPath(parentSessionId)}/side-threads/${sideSessionId}`,
    );
  },
};
