type SelectorFixture = {
  kind: 'school' | 'club';
  api: string;
  organization: string;
  team: string;
  opponent: string;
  tokens: Record<string, string>;
};

// Real PostgreSQL fixture from draft PR #650; no stubbed API responses.
(Cypress.env('trialFinal') ? describe : describe.skip)('Trial-only Team selection', () => {
  const fixture = Cypress.env('trialFinal') as SelectorFixture;
  it('offers trial-only staff explicit Team selection without an independent pilot grant', () => {
    const api = fixture.api;
    const prefix = `/${fixture.kind === 'school' ? 'schools' : 'clubs'}/${fixture.organization}`;
    const request = (method: string, path: string, actor = 'admin', body?: object) =>
      cy.request({
        method,
        url: api + path,
        body,
        headers: { Authorization: `Bearer ${fixture.tokens[actor]}` },
        failOnStatusCode: false,
      });
    request(
      'PUT',
      `/api/organizations/${fixture.organization}/team-performance/trial-availability`,
      'operator',
      { enabled: true, reason: 'Synthetic multi-Team access check' },
    )
      .its('status')
      .should('eq', 200);
    request('GET', `/api/organizations/${fixture.organization}/teams`).then((response) => {
      expect(response.status).to.eq(200);
      expect(response.body.map((team: { id: string }) => team.id))
        .to.include(fixture.team)
        .and.include(fixture.opponent);
    });
    request('GET', `/api/organizations/${fixture.organization}/team-performance/teams`)
      .its('status')
      .should('eq', 403);
    cy.intercept('GET', `**/team-performance/teams/${fixture.opponent}/trial`).as('selectedTrial');
    cy.visit(`${prefix}/team-performance`, {
      onBeforeLoad(win) {
        win.localStorage.setItem('cricksy_token', fixture.tokens.admin);
      },
    });
    // Preserve PR #650's strict assertion verbatim.
    cy.get('select[aria-label="Team"]').should('be.visible').select(fixture.opponent);
    cy.wait('@selectedTrial').its('response.statusCode').should('eq', 200);
    cy.get('select[aria-label="Team"]').should('have.value', fixture.opponent);
    cy.contains('Loading trial status').should('not.exist');
    cy.get('[aria-label="Overs limit"]').should('not.exist');
    cy.get('[aria-labelledby="recent-form-heading"]').should('not.exist');
    cy.get('[aria-labelledby="phase-heading"]').should('not.exist');
    request(
      'GET',
      `/api/organizations/${fixture.organization}/team-performance/teams/${fixture.opponent}/trial`,
    )
      .its('status')
      .should('eq', 200);
    request(
      'GET',
      `/api/organizations/${fixture.organization}/team-performance/teams/${fixture.opponent}/coach-report?as_of_date=2026-11-22`,
    )
      .its('status')
      .should('eq', 403);
    request(
      'PUT',
      `/api/organizations/${fixture.organization}/team-performance/trial-availability`,
      'operator',
      { enabled: false, reason: 'Synthetic revocation check' },
    ).its('status').should('eq', 200);
    cy.reload();
    cy.contains('Trial status is unavailable for this Team or organization.').should('be.visible');
    cy.get('[aria-labelledby="coach-report-heading"]').should('not.exist');
    cy.get('select[aria-label="Team"]').should('be.visible');
    cy.visit(`${prefix}/teams`);
    cy.contains('A Synthetic adult primary XI').should('be.visible');
  });
});
