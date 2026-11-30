<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';

import * as api from '@/services/operationalIncidentsApi';
import { useAuthStore } from '@/stores/authStore';
import type { DeliveryHistory, IncidentActionKind, IncidentDetail, IncidentList, IncidentReason, IncidentState } from '@/types/operationalIncidents';

const auth = useAuthStore();
const allowed = computed(() => auth.isSuper && auth.isLoggedIn);
const list = ref<IncidentList | null>(null);
const detail = ref<IncidentDetail | null>(null);
const deliveries = ref<DeliveryHistory | null>(null);
const state = ref<IncidentState | ''>('');
const offset = ref(0);
const deliveryOffset = ref(0);
const loading = ref(false);
const busy = ref(false);
const message = ref('');
const reason = ref<IncidentReason>('investigating');
let generation = 0;
let controller = new AbortController();
// A lost action response retains the exact request body/ID until reconciliation.
let pending: { id: string; version: number; action: IncidentActionKind; reason: IncidentReason; request: string } | null = null;
const uncertain = ref(false);

function invalidate() {
  generation += 1;
  controller.abort();
  controller = new AbortController();
}
function clear() {
  invalidate();
  list.value = null;
  detail.value = null;
  deliveries.value = null;
  pending = null;
  uncertain.value = false;
  busy.value = false;
  loading.value = false;
}
function failure(error: unknown) {
  const status = (error as { status?: number })?.status;
  const disabled = status === 503 && (error as { detail?: unknown })?.detail === 'Operational incidents are disabled';
  // The existing active-user dependency uses 400 for a deactivated account.
  if (status === 400 || status === 401 || status === 403 || disabled) {
    clear();
    message.value = 'Administrative access is unavailable.';
  } else {
    message.value = status === 409 ? 'The incident changed. Refresh before acting.' : 'The operation could not be confirmed. Refresh or reconcile the pending action.';
  }
}
async function refresh() {
  if (!allowed.value || busy.value || uncertain.value) return;
  invalidate();
  const current = generation;
  detail.value = null;
  deliveries.value = null;
  loading.value = true;
  message.value = '';
  try {
    const result = await api.listIncidents(state.value, offset.value, controller.signal);
    if (current === generation && allowed.value) list.value = result;
  } catch (error) {
    if (current === generation) { list.value = null; failure(error); }
  } finally { if (current === generation) loading.value = false; }
}
async function select(id: string) {
  if (!allowed.value || busy.value || uncertain.value) return;
  invalidate();
  const current = generation;
  detail.value = null;
  deliveries.value = null;
  deliveryOffset.value = 0;
  loading.value = true;
  message.value = '';
  try {
    const [nextDetail, nextDeliveries] = await Promise.all([api.getIncident(id, controller.signal), api.getIncidentDeliveries(id, controller.signal)]);
    if (current === generation && allowed.value) { detail.value = nextDetail; deliveries.value = nextDeliveries; }
  } catch (error) { if (current === generation) failure(error); }
  finally { if (current === generation) loading.value = false; }
}
async function olderEvents() {
  if (!detail.value || busy.value || loading.value || uncertain.value) return;
  const current = generation;
  const id = detail.value.incident.id;
  const before = detail.value.events[detail.value.events.length - 1]?.sequence;
  loading.value = true;
  try {
    const result = await api.getIncident(id, controller.signal, before);
    if (current === generation && detail.value?.incident.id === id) { detail.value.events.push(...result.events); detail.value.events_complete = result.events_complete; }
  } catch (error) { if (current === generation) failure(error); }
  finally { if (current === generation) loading.value = false; }
}
async function deliveryPage(delta: number) {
  if (!detail.value || loading.value || busy.value || uncertain.value) return;
  const current = generation;
  const next = Math.max(0, deliveryOffset.value + delta);
  loading.value = true;
  try {
    const result = await api.getIncidentDeliveries(detail.value.incident.id, controller.signal, next);
    if (current === generation && allowed.value) { deliveries.value = result; deliveryOffset.value = next; }
  } catch (error) { if (current === generation) failure(error); }
  finally { if (current === generation) loading.value = false; }
}
async function olderAttempts(notificationId: string) {
  if (!detail.value || !deliveries.value || loading.value || busy.value || uncertain.value) return;
  const row = deliveries.value.items.find((item) => item.id === notificationId);
  const before = row?.attempts[row.attempts.length - 1]?.sequence;
  if (!row || !before) return;
  const current = generation;
  loading.value = true;
  try {
    const result = await api.getOlderDeliveryAttempts(detail.value.incident.id, notificationId, before, controller.signal);
    const older = result.items[0];
    if (current === generation && allowed.value && older) { row.attempts.push(...older.attempts); row.attempts_complete = older.attempts_complete; }
  } catch (error) { if (current === generation) failure(error); }
  finally { if (current === generation) loading.value = false; }
}
async function act(action: IncidentActionKind, retry = false) {
  if (!allowed.value || !detail.value || busy.value || (uncertain.value && !retry)) return;
  if (!retry) pending = { id: detail.value.incident.id, version: detail.value.incident.version, action, reason: reason.value, request: crypto.randomUUID() };
  if (!pending) return;
  const intent = pending;
  const current = generation;
  busy.value = true;
  message.value = '';
  try {
    await api.actOnIncident(intent.id, intent.version, intent.action, intent.reason, intent.request, controller.signal);
    if (current !== generation || !allowed.value) return;
    pending = null;
    uncertain.value = false;
    busy.value = false;
    await select(intent.id);
  } catch (error) {
    if (current !== generation) return;
    const status = (error as { status?: number })?.status;
    uncertain.value = status !== 401 && status !== 403 && status !== 409 && status !== 422;
    if (!uncertain.value) pending = null;
    failure(error);
  } finally { if (current === generation) busy.value = false; }
}
function page(delta: number) { offset.value = Math.max(0, offset.value + delta); void refresh(); }
watch([() => auth.user?.id, () => auth.token, allowed], () => { clear(); message.value = ''; if (allowed.value) void refresh(); }, { immediate: true });
watch(state, () => { offset.value = 0; void refresh(); });
onBeforeUnmount(clear);
</script>

<template>
  <main class="incidents">
    <h1>Operational incidents</h1>
    <p v-if="!allowed" role="alert">Administrative access is required.</p>
    <template v-else>
      <p>Private operations. Incident decisions do not alter evidence or trial consumption.</p>
      <p data-test="monitoring-status">Monitoring coverage: unknown. Bounded scans cannot establish a healthy system.</p>
      <p v-if="list">Last detection: {{ list.monitoring.last_detection_at || 'Not observed' }}. Notification provider: {{ list.delivery.provider_configured ? 'Configured' : 'Unavailable' }}. Delivery {{ list.delivery.enabled ? 'enabled' : 'disabled' }}.</p>
      <p v-if="list?.recovery">Recovery control: {{ list.recovery.paused ? 'Paused' : 'Unpaused' }}. This does not establish worker or service availability.</p>
      <p v-if="message" role="alert">{{ message }}</p>
      <p v-if="loading" role="status">Loading operational records…</p>
      <label>State <select v-model="state" :disabled="busy || uncertain"><option value="">All</option><option value="open">Open</option><option value="acknowledged">Acknowledged</option><option value="resolved">Resolved</option><option value="disposed">Disposed</option></select></label>
      <button :disabled="busy || uncertain" @click="refresh">Refresh</button>
      <ul aria-label="Incidents">
        <li v-for="item in list?.items" :key="item.id"><button :disabled="busy || uncertain" :data-test="`incident-${item.id}`" @click="select(item.id)">{{ item.severity }} · {{ item.code }} · {{ item.state }} · occurrences {{ item.occurrences }} · escalation {{ item.escalation }}</button></li>
      </ul>
      <p v-if="list && !list.items.length">No incidents on this page. Monitoring coverage remains unknown.</p>
      <button :disabled="offset === 0 || busy || uncertain" @click="page(-50)">Previous incidents</button>
      <button :disabled="!list || offset + 50 >= list.total || busy || uncertain" @click="page(50)">Next incidents</button>
      <section v-if="detail" aria-label="Incident detail" data-test="incident-detail">
        <h2>{{ detail.incident.code }}</h2>
        <p v-if="detail.source">Private source: {{ detail.source.kind }} · {{ detail.source.reference }}</p>
        <p>{{ detail.incident.state }} · {{ detail.incident.severity }} · version {{ detail.incident.version }}</p>
        <p>Acknowledge by {{ detail.incident.acknowledge_by }}. Next escalation {{ detail.incident.escalate_at }}.</p>
        <p>Review-required evidence needs separate authorized review. Closing an incident cannot repair or approve evidence.</p>
        <template v-if="['open', 'acknowledged'].includes(detail.incident.state)">
          <label>Decision reason <select v-model="reason" :disabled="busy || uncertain"><option value="investigating">Investigating</option><option value="awaiting_review">Awaiting evidence review</option><option value="verified_recovered">Recovery verified</option><option value="false_positive">False positive</option><option value="duplicate">Duplicate</option><option value="safety_hold">Safety hold</option><option value="approved_resume">Approved resume</option></select></label>
          <button :disabled="busy || uncertain || detail.incident.state !== 'open' || reason !== 'investigating'" @click="act('acknowledge')">Acknowledge</button>
          <button :disabled="busy || uncertain || !['investigating','awaiting_review','false_positive','duplicate'].includes(reason)" @click="act('disposition')">Record disposition</button>
          <button :disabled="busy || uncertain || reason !== 'verified_recovered'" @click="act('resolve')">Resolve incident</button>
          <button :disabled="busy || uncertain || reason !== 'safety_hold'" @click="act('pause')">Pause recovery globally</button>
          <button :disabled="busy || uncertain || reason !== 'approved_resume'" @click="act('resume')">Resume recovery globally</button>
        </template>
        <button v-if="uncertain" :disabled="busy" @click="act('acknowledge', true)">Reconcile pending action</button>
        <h3>Immutable event history</h3>
        <ol><li v-for="entry in detail.events" :key="entry.id">{{ entry.sequence }} · {{ entry.kind }} · {{ entry.actor_kind }} · {{ entry.actor_reference }} · {{ entry.reason_code }} · {{ entry.recorded_at }}</li></ol>
        <button v-if="!detail.events_complete" :disabled="loading || busy || uncertain" @click="olderEvents">Older events</button>
        <h3>Notification delivery evidence</h3>
        <p>Provider confirmation does not establish human acknowledgement. Unknown outcomes are never displayed as delivered.</p>
        <ul><li v-for="delivery in deliveries?.items" :key="delivery.id">{{ delivery.channel }} · {{ delivery.target }} · {{ delivery.state }} · sends {{ delivery.send_count }}<ul><li v-for="attempt in delivery.attempts" :key="attempt.sequence">{{ attempt.kind }} · {{ attempt.outcome }} · {{ attempt.confirmed ? 'Provider confirmed' : 'Unconfirmed' }}</li></ul><button v-if="!delivery.attempts_complete" :disabled="loading || busy || uncertain" @click="olderAttempts(delivery.id)">Older delivery attempts</button></li></ul>
        <button :disabled="deliveryOffset === 0 || loading || busy || uncertain" @click="deliveryPage(-50)">Previous deliveries</button>
        <button :disabled="deliveries?.items.length !== 50 || loading || busy || uncertain" @click="deliveryPage(50)">Next deliveries</button>
      </section>
    </template>
  </main>
</template>

<style scoped>
.incidents { max-width: 72rem; margin: auto; padding: 1rem; }
button, select { margin: .35rem; }
li { overflow-wrap: anywhere; }
[role='alert'] { color: var(--pico-del-color, #a21d26); }
</style>
