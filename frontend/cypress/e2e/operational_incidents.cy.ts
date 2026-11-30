// Isolated browser contract fixtures. Authorization is independently tested
// against migrated PostgreSQL; these intercepts never contact a live provider.
const root = '**/api/admin/operational-incidents';
const initial = { id: 'incident-browser', code: 'monitor_incomplete', severity: 'warning', state: 'open', version: 1, occurrences: 4, escalation: 1, first_seen_at: '2026-11-30T12:00:00Z', last_seen_at: '2026-11-30T12:05:00Z', acknowledge_by: '2026-11-30T12:05:00Z', escalate_at: '2026-11-30T12:20:00Z' };

function fixtures(lostResponse = false) {
  let incident = { ...initial };
  let rejected = false;
  const requests = new Map<string, unknown>();
  cy.intercept('GET', `${root}?*`, (req) => {
    if (rejected) { req.reply({ statusCode: 403, body: { detail: 'Denied' } }); return; }
    req.reply({ items: [incident], total: 1, limit: 50, offset: 0, monitoring: { coverage: 'unknown', reason: 'bounded_scans_not_exhaustive', last_detection_at: null }, delivery: { enabled: false, provider_configured: false, counts: { unknown: 1 } } });
  }).as('incidents');
  cy.intercept('GET', `${root}/incident-browser`, (req) => req.reply({ incident, events: [{ id: 'event-browser', sequence: 1, kind: 'detected', actor_kind: 'service', reason_code: 'investigating', recorded_at: initial.first_seen_at }], events_complete: true })).as('detail');
  cy.intercept('GET', `${root}/incident-browser/deliveries?*`, { items: [{ id: 'delivery-browser', state: 'unknown', channel: 'mobile', target: 'backup', send_count: 1, attempts: [{ sequence: 1, kind: 'send', outcome: 'unknown', confirmed: false, recorded_at: initial.first_seen_at }], attempts_complete: true }], limit: 50, offset: 0, provider_configured: false }).as('deliveries');
  cy.intercept('POST', `${root}/incident-browser/actions`, (req) => {
    expect(Object.keys(req.body).sort()).to.deep.equal(['action', 'expected_version', 'reason_code', 'request_id']);
    const prior = requests.get(req.body.request_id);
    if (prior) { expect(req.body).to.deep.equal(prior); req.reply(incident); return; }
    expect(req.body.expected_version).to.equal(incident.version);
    requests.set(req.body.request_id, req.body);
    incident = { ...incident, state: 'acknowledged', version: incident.version + 1 };
    if (lostResponse) { req.reply({ statusCode: 503, body: { detail: 'Synthetic lost response' } }); return; }
    req.reply(incident);
  }).as('action');
  return { revoke: () => { rejected = true; } };
}

describe('Private OR-4 operational incident dashboard', () => {
  it('shows unknown coverage, escalation and unconfirmed delivery on mobile', () => {
    fixtures(); cy.viewport(390, 844);
    cy.visitWithAuth('/admin/operational-incidents', 'superuser'); cy.wait('@incidents');
    cy.get('[data-test=monitoring-status]').should('contain.text', 'unknown');
    cy.get('[data-test=incident-incident-browser]').should('contain.text', 'escalation 1').click();
    cy.wait(['@detail', '@deliveries']);
    cy.get('[data-test=incident-detail]').should('contain.text', 'Unconfirmed').and('not.contain.text', 'Provider confirmed');
    cy.contains('button', 'Resume recovery globally').should('be.disabled');
    cy.contains('button', 'Acknowledge').click(); cy.wait('@action');
    cy.get('[data-test=incident-detail]').should('contain.text', 'acknowledged');
  });
  it('reconciles an uncertain action using its original request', () => {
    fixtures(true); cy.visitWithAuth('/admin/operational-incidents', 'superuser'); cy.wait('@incidents');
    cy.get('[data-test=incident-incident-browser]').click(); cy.wait(['@detail', '@deliveries']);
    cy.contains('button', 'Acknowledge').click(); cy.wait('@action');
    cy.contains('button', 'Refresh').should('be.disabled');
    cy.contains('button', 'Reconcile pending action').click(); cy.wait('@action');
    cy.contains('button', 'Reconcile pending action').should('not.exist');
  });
  it('clears private records following API authorization revocation', () => {
    const controls = fixtures(); cy.visitWithAuth('/admin/operational-incidents', 'superuser'); cy.wait('@incidents');
    cy.get('[data-test=incident-incident-browser]').click(); cy.wait(['@detail', '@deliveries']);
    cy.then(() => controls.revoke()); cy.contains('button', 'Refresh').click(); cy.wait('@incidents');
    cy.get('[data-test=incident-detail]').should('not.exist');
    cy.get('[data-test=incident-incident-browser]').should('not.exist');
    cy.contains('Administrative access is unavailable').should('be.visible');
  });
  it('denies organization staff the central administrative route', () => {
    fixtures(); cy.visitWithAuth('/admin/operational-incidents', 'org_pro');
    cy.location('pathname').should('not.equal', '/admin/operational-incidents');
    cy.get('[data-test=incident-detail]').should('not.exist');
  });
});
