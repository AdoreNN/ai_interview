import type { Interview, Session } from "./api-v2.generated";

export type ExperienceLevel = Session["level"];
export type SessionStatus = Session["status"];
export type InterviewSession = Pick<Session,
  "session_id" | "created_at" | "title" | "target_position" | "level" | "status" | "mode" | "answer_limit_seconds"
> & { has_resume: boolean; portfolio?: Session["portfolio"]; context?: Pick<Session, "resume_job" | "portfolio_job"> };

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  answerId?: string | null;
  audioKey?: string;
}

export interface Evaluation {
  skill: string;
  score: number;
  reason?: string | null;
}

export interface AnalystStats {
  answered_questions: number;
  overall_score: number | null;
  overall_band_label: string | null;
  is_preliminary: boolean;
  by_agent: Record<string, number>;
}

export interface AnalystFeedback {
  summary: string;
  strengths: string[];
  weaknesses: string[];
  recommendations: string[];
}

export type StageAgent = "hr" | "tech" | "manager";

export interface StageProgress {
  agent: StageAgent;
  topics_total: number;
  topics_done: number;
  status: "done" | "current" | "upcoming";
}

export interface InterviewProgress {
  percent: number;
  stages: StageProgress[];
}

export interface InterviewResponse extends Partial<Pick<Interview,
  "question" | "turn_job" | "transcription_job" | "report_status" | "report_job_id"
>> {
  tts_enabled?: boolean;
  stt_enabled?: boolean;
  status: SessionStatus;
  current_question: string | null;
  final_feedback: {
    skill_averages?: Record<string, number>;
    weaknesses?: string[];
    analyst?: { stats: AnalystStats; feedback: AnalystFeedback };
  } | null;
  evaluation_log: Evaluation[];
  messages: ChatMessage[];
  // нет в демо-режиме: там прогресс считается на фронте
  progress?: InterviewProgress;
}
