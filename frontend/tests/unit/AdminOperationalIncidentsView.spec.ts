import { flushPromises, mount } from '@vue/test-utils';
import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import * as api from '@/services/operationalIncidentsApi';
import { useAuthStore } from '@/stores/authStore';
import type { IncidentDetail, IncidentList, OperationalIncident } from '@/types/operationalIncidents';
import AdminOperationalIncidentsView from '@/views/AdminOperationalIncidentsView.vue';

vi.mock('@/services/operationalIncidentsApi');
const incident: OperationalIncident = { id: 'incident-a', code: 'monitor_incomplete', severity: 'warning', state: 'open', version: 1, occurrences: 2, escalation: 1, first_seen_at: '2026-11-30T12:00:00Z', last_seen_at: '2026-11-30T12:05:00Z', acknowledge_by: '2026-11-30T12:05:00Z', escalate_at: '2026-11-30T12:20:00Z' };
const list: IncidentList = { items: [incident], total: 1, limit: 50, offset: 0, monitoring: { coverage: 'unknown', reason: 'bounded_scans_not_exhaustive', last_detection_at: null }, delivery: { enabled: false, provider_configured: false, counts: { unknown: 1 } } };
const detail: IncidentDetail = { incident, events: [{ id: 'event-a', sequence: 1, kind: 'detected', actor_kind: 'service', reason_code: 'investigating', recorded_at: incident.first_seen_at }], events_complete: true };

function defer<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>((r) => { resolve = r; }); return { resolve, promise }; }
function button(wrapper: ReturnType<typeof mount>, label: string) { return wrapper.findAll('button').find((entry) => entry.text() === label)!; }
function start(admin = true) {
  const auth = useAuthStore();
  auth.$patch({ token: 'synthetic-token', user: { id: 'operator-a', email: 'operator@example.test', role: admin ? 'superuser' : 'org_pro', is_superuser: admin } });
  return mount(AdminOperationalIncidentsView);
}

beforeEach(() => {
  setActivePinia(createPinia());
  vi.resetAllMocks();
  vi.mocked(api.listIncidents).mockResolvedValue(structuredClone(list));
  vi.mocked(api.getIncident).mockResolvedValue(structuredClone(detail));
  vi.mocked(api.getIncidentDeliveries).mockResolvedValue({ items: [{ id: 'delivery-a', state: 'unknown', channel: 'email', target: 'primary', send_count: 1, attempts: [{ sequence: 1, kind: 'send', outcome: 'unknown', confirmed: false, recorded_at: incident.first_seen_at }], attempts_complete: true }], limit: 50, offset: 0, provider_configured: false });
  vi.mocked(api.actOnIncident).mockResolvedValue({ ...incident, version: 2, state: 'acknowledged' });
});

describe('Private operational incidents', () => {
  it('does not request private records for organization administrators', async () => {
    const wrapper = start(false); await flushPromises();
    expect(wrapper.text()).toContain('Administrative access is required');
    expect(api.listIncidents).not.toHaveBeenCalled();
  });
  it('shows incomplete monitoring as unknown and delivery as unconfirmed', async () => {
    const wrapper = start(); await flushPromises();
    expect(wrapper.get('[data-test=monitoring-status]').text()).toContain('unknown');
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    expect(wrapper.text()).toContain('Unconfirmed');
    expect(wrapper.text()).not.toContain('Provider confirmed');
    expect(wrapper.text()).toContain('Notification provider: Unavailable');
  });
  it('uses optimistic version and stable request identifier for acknowledgement', async () => {
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    await button(wrapper, 'Acknowledge').trigger('click'); await flushPromises();
    expect(api.actOnIncident).toHaveBeenCalledWith('incident-a', 1, 'acknowledge', 'investigating', expect.any(String), expect.any(AbortSignal));
  });
  it('reconciles a lost action response with the exact original intent', async () => {
    vi.mocked(api.actOnIncident).mockRejectedValueOnce(new Error('network'));
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    await button(wrapper, 'Acknowledge').trigger('click'); await flushPromises();
    expect(button(wrapper, 'Refresh').attributes('disabled')).toBeDefined();
    await button(wrapper, 'Reconcile pending action').trigger('click'); await flushPromises();
    expect(vi.mocked(api.actOnIncident).mock.calls[0]).toEqual(vi.mocked(api.actOnIncident).mock.calls[1]);
  });
  it('requires explicit reasons before global pause and resume', async () => {
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    expect(button(wrapper, 'Resume recovery globally').attributes('disabled')).toBeDefined();
    await wrapper.findAll('select')[1].setValue('safety_hold');
    await button(wrapper, 'Pause recovery globally').trigger('click'); await flushPromises();
    expect(api.actOnIncident).toHaveBeenCalledWith('incident-a', 1, 'pause', 'safety_hold', expect.any(String), expect.any(AbortSignal));
  });
  it('clears records and aborts pending reads on access revocation', async () => {
    const waiting = defer<IncidentDetail>();
    vi.mocked(api.getIncident).mockReturnValueOnce(waiting.promise);
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    const signal = vi.mocked(api.getIncident).mock.calls[0][1];
    useAuthStore().user!.is_superuser = false;
    useAuthStore().user!.role = 'org_pro'; await flushPromises();
    expect(signal?.aborted).toBe(true);
    waiting.resolve(structuredClone(detail)); await flushPromises();
    expect(wrapper.find('[data-test=incident-detail]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('monitor_incomplete');
  });
  it('ignores stale selection responses', async () => {
    const waiting = defer<IncidentDetail>();
    vi.mocked(api.getIncident).mockReturnValueOnce(waiting.promise).mockResolvedValueOnce({ ...detail, incident: { ...incident, id: 'incident-b', code: 'dispatch_failed' } });
    vi.mocked(api.listIncidents).mockResolvedValue({ ...list, items: [incident, { ...incident, id: 'incident-b' }] });
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click');
    await wrapper.get('[data-test=incident-incident-b]').trigger('click'); await flushPromises();
    waiting.resolve(detail); await flushPromises();
    expect(wrapper.get('[data-test=incident-detail]').text()).toContain('dispatch_failed');
    expect(wrapper.get('[data-test=incident-detail]').text()).not.toContain('monitor_incomplete');
  });
  it.each([400, 401, 403])('clears private state when API authorization returns %s', async (status) => {
    const wrapper = start(); await flushPromises();
    vi.mocked(api.getIncident).mockRejectedValueOnce(Object.assign(new Error('unavailable'), { status }));
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    expect(wrapper.text()).toContain('Administrative access is unavailable');
    expect(wrapper.find('[data-test=incident-incident-a]').exists()).toBe(false);
  });
  it('clears private detail when the incident service gate is disabled', async () => {
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    vi.mocked(api.actOnIncident).mockRejectedValueOnce(Object.assign(new Error('disabled'), { status: 503, detail: 'Operational incidents are disabled' }));
    await button(wrapper, 'Acknowledge').trigger('click'); await flushPromises();
    expect(wrapper.find('[data-test=incident-detail]').exists()).toBe(false);
    expect(wrapper.find('[data-test=incident-incident-a]').exists()).toBe(false);
    expect(wrapper.text()).not.toContain('Reconcile pending action');
  });
  it('loads retained older events by sequence without replacing the current incident', async () => {
    vi.mocked(api.getIncident).mockResolvedValueOnce({ ...detail, incident: { ...incident, version: 101 }, events: [{ ...detail.events[0], sequence: 101 }], events_complete: false }).mockResolvedValueOnce({ ...detail, events: [{ ...detail.events[0], id: 'older', sequence: 100 }] });
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    await button(wrapper, 'Older events').trigger('click'); await flushPromises();
    expect(api.getIncident).toHaveBeenLastCalledWith('incident-a', expect.any(AbortSignal), 101);
    expect(wrapper.get('[data-test=incident-detail]').text()).toContain('100 · detected');
  });
  it('shows concurrency conflicts without automatic action replay', async () => {
    vi.mocked(api.actOnIncident).mockRejectedValueOnce(Object.assign(new Error('conflict'), { status: 409 }));
    const wrapper = start(); await flushPromises();
    await wrapper.get('[data-test=incident-incident-a]').trigger('click'); await flushPromises();
    await button(wrapper, 'Acknowledge').trigger('click'); await flushPromises();
    expect(wrapper.text()).toContain('Refresh before acting');
    expect(wrapper.text()).not.toContain('Reconcile pending action');
    expect(api.actOnIncident).toHaveBeenCalledTimes(1);
  });
});
