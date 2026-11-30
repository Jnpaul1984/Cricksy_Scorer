export type IncidentState = 'open' | 'acknowledged' | 'resolved' | 'disposed';
export type IncidentActionKind = 'acknowledge' | 'disposition' | 'resolve' | 'pause' | 'resume';
export type IncidentReason = 'investigating' | 'awaiting_review' | 'verified_recovered' | 'false_positive' | 'duplicate' | 'safety_hold' | 'approved_resume';
export interface OperationalIncident {
  id: string;
  code: string;
  severity: 'warning' | 'critical';
  state: IncidentState;
  version: number;
  occurrences: number;
  escalation: number;
  first_seen_at: string;
  last_seen_at: string;
  acknowledge_by: string;
  escalate_at: string;
}
export interface IncidentEvent {
  id: string;
  sequence: number;
  kind: string;
  actor_kind: 'human' | 'service' | 'system';
  actor_reference?: string;
  source_audit_id?: string | null;
  reason_code: string;
  recorded_at: string;
}
export interface IncidentList {
  recovery?: { paused: boolean };
  items: OperationalIncident[];
  total: number;
  limit: number;
  offset: number;
  monitoring: { coverage: 'unknown'; reason: string; last_detection_at: string | null };
  delivery: { enabled: boolean; provider_configured: boolean; counts: Record<string, number> };
}
export interface IncidentDetail {
  incident: OperationalIncident;
  source?: { kind: string; reference: string };
  events: IncidentEvent[];
  events_complete: boolean;
}
export interface DeliveryHistory {
  items: {
    id: string;
    state: string;
    channel: string;
    target: string;
    send_count: number;
    attempts: { sequence: number; kind: string; outcome: string; confirmed: boolean; recorded_at: string }[];
    attempts_complete: boolean;
  }[];
  limit: number;
  offset: number;
  provider_configured: boolean;
}
