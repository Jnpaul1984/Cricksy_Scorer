import { apiRequest } from '@/services/api';
import type { DeliveryHistory, IncidentActionKind, IncidentDetail, IncidentList, IncidentReason, IncidentState, OperationalIncident } from '@/types/operationalIncidents';

const root = '/api/admin/operational-incidents';
const options = (signal?: AbortSignal) => ({ signal, ignoreUrlOverride: true });
export const listIncidents = (state: IncidentState | '', offset: number, signal?: AbortSignal) =>
  apiRequest<IncidentList>(`${root}?limit=50&offset=${offset}${state ? `&state=${state}` : ''}`, options(signal));
export const getIncident = (id: string, signal?: AbortSignal, before?: number) =>
  apiRequest<IncidentDetail>(`${root}/${encodeURIComponent(id)}${before ? `?before_sequence=${before}` : ''}`, options(signal));
export const getIncidentDeliveries = (id: string, signal?: AbortSignal, offset = 0) =>
  apiRequest<DeliveryHistory>(`${root}/${encodeURIComponent(id)}/deliveries?limit=50&offset=${offset}`, options(signal));
export const getOlderDeliveryAttempts = (id: string, notificationId: string, before: number, signal?: AbortSignal) =>
  apiRequest<DeliveryHistory>(`${root}/${encodeURIComponent(id)}/deliveries?notification_id=${encodeURIComponent(notificationId)}&before_sequence=${before}`, options(signal));
export const actOnIncident = (id: string, expectedVersion: number, action: IncidentActionKind, reason: IncidentReason, requestId: string, signal?: AbortSignal) =>
  apiRequest<OperationalIncident>(`${root}/${encodeURIComponent(id)}/actions`, { ...options(signal), method: 'POST', body: JSON.stringify({ request_id: requestId, expected_version: expectedVersion, action, reason_code: reason }) });
