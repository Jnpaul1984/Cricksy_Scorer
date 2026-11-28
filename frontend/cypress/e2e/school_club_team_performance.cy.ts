const timestamp = '2026-01-01T00:00:00Z';

const performance = (organizationId: string, teamId: string) => ({
  organization_id: organizationId,
  team_id: teamId,
  overs_limit: 20,
  completeness: 'unknown',
  batting: {
    team_runs: 19,
    bat_runs: 19,
    wides: 0,
    no_ball_penalties: 0,
    byes: 0,
    leg_byes: 0,
    wickets_lost: 0,
    legal_balls: 11,
    legal_dots: 1,
    fours: 1,
    sixes: 0,
    run_rate: 10.36,
    legal_dot_percentage: 9.09,
    runs_per_wicket: null,
  },
  bowling: {
    opposition_team_runs: 13,
    bowler_charged_runs: 9,
    wides: 0,
    no_ball_penalties: 0,
    byes: 0,
    leg_byes: 0,
    team_wickets: 1,
    bowler_credited_wickets: 1,
    legal_balls: 6,
    legal_dots: 1,
    team_concession_rate: 13,
    bowling_economy: 9,
    legal_dot_percentage: 16.67,
  },
  coverage: {
    status: 'usable_recorded_data',
    eligible_games: 1,
    included_games: 1,
    usable_batting_innings: 1,
    usable_bowling_innings: 1,
    used_delivery_rows: 17,
    observed_delivery_rows: 17,
    excluded_games: 0,
    excluded_innings: 0,
    cohort_excluded_games: 0,
    cohort_exclusion_counts: {},
    no_ledger_games: 0,
    invalid_data_games: 0,
    invalid_data_innings: 0,
    warning_counts: {},
  },
});

function stubOrganization(
  kind: 'school' | 'club',
  id: string,
  trialStatus?: {
    state: string;
    games_used: number;
    games_remaining: number;
    expires_at: string | null;
    report_access_until: string | null;
  },
) {
  const base = kind === 'school' ? 'schools' : 'clubs';
  const organization = {
    id,
    name: kind === 'school' ? 'Central School' : 'Central Cricket Club',
    organization_type: kind,
    status: 'active',
    membership_role: 'coach',
    created_by_user_id: 'coach-a',
    created_at: timestamp,
    updated_at: timestamp,
  };
  cy.intercept('GET', `**/api/organizations/${id}`, organization);
  cy.intercept('GET', `**/api/organizations/${id}/me`, {
    id: `membership-${id}`,
    organization_id: id,
    user_id: 'coach-a',
    role: 'coach',
    status: 'active',
    created_by_user_id: null,
    created_at: timestamp,
    updated_at: timestamp,
  });
  cy.intercept('GET', `**/api/organizations/${id}/entitlements`, {
    id: `entitlement-${id}`,
    organization_id: id,
    plan_key: kind === 'school' ? 'school_free' : 'club_free',
    status: 'active',
    source: 'system',
    effective_from: timestamp,
    effective_until: null,
    capabilities: [],
    excluded_capabilities: [],
    created_at: timestamp,
    updated_at: timestamp,
  });
  cy.intercept('GET', `**/api/organizations/${id}/team-performance/teams`, [
    {
      id: 'team-active',
      name: 'First XI',
      status: 'active',
    },
    {
      id: 'team-archived',
      name: 'Archive XI',
      status: 'archived',
    },
  ]);
  cy.intercept('GET', `**/api/organizations/${id}/team-performance/teams/*/trial`,
    trialStatus || { statusCode: 403, body: { detail: 'Trial unavailable' } },
  ).as(`trialStatus-${id}`);
  cy.intercept(
    {
      method: 'GET',
      pathname: `**/api/organizations/${id}/team-performance/teams/*`,
      query: { overs_limit: '*' },
    },
    (req) => {
      const teamId = req.url.includes('team-archived') ? 'team-archived' : 'team-active';
      req.reply(performance(id, teamId));
    },
  ).as(`teamPerformance-${id}`);
  const readiness = {
    organization_id: id,
    team_id: 'team-active',
    as_of_date: '2026-05-01',
    required_history: 5,
    usable_prior_match_count: 0,
    remaining_match_count: 5,
    state: 'not_ready',
    usable_batting_match_count: 0,
    usable_bowling_match_count: 0,
    exclusion_counts: {},
  };
  cy.intercept(
    'GET',
    `**/api/organizations/${id}/team-performance/teams/*/recent-form?as_of_date=*`,
    {
      readiness,
      sample_size: 0,
      completeness: 'unknown',
      recorded_delivery_rows: 0,
      batting: null,
      bowling: null,
      matches: [],
    },
  ).as('defaultRecentForm');
  cy.intercept('GET', `**/api/organizations/${id}/team-performance/teams/*/phases?as_of_date=*`, {
    readiness,
    sample_size: 0,
    completeness: 'unknown',
    phase_unavailable_matches: 0,
    phases: [],
  }).as('defaultPhases');
  cy.visitWithAuth(`/${base}/${id}/team-performance`, 'free');
}

(Cypress.env('trialLive') ? describe.skip : describe)('School/Club Team Performance staff pilot', () => {
  for (const [kind, id, title] of [
    ['school', 'school-pilot', 'Central School'],
    ['club', 'club-pilot', 'Central Cricket Club'],
  ] as const) {
    it(`shows the authorized ${kind} trial allowance and report deadline without consuming on load`, () => {
      stubOrganization(kind, id, {
        state: 'exhausted', games_used: 3, games_remaining: 0,
        expires_at: '2027-02-26T12:00:00Z',
        report_access_until: '2026-12-14T12:00:00Z',
      });
      cy.wait(`@trialStatus-${id}`);
      cy.contains('Games used: 3. Games remaining: 0.').should('be.visible');
      cy.contains('Retained report available until: 2026-12-14T12:00:00Z').should('be.visible');
      cy.contains('Activate eligible Team trial').should('not.exist');
    });

    it(`renders the private ${kind} aggregate workspace and exact selected scope`, () => {
      stubOrganization(kind, id);
      cy.contains('h1', title).should('be.visible');
      cy.contains('h2', 'Team Performance').should('be.visible');
      cy.contains(
        'Based on recorded delivery data. Historical completeness has not been verified.',
      ).should('be.visible');
      cy.contains('Team runs').parent().should('contain', '19');
      cy.contains('Legal balls (overs)').parent().should('contain', '11 (1.5)');
      cy.contains('Player average').should('not.exist');
      cy.wait(`@teamPerformance-${id}`);

      cy.get('select[aria-label="Team"]').select('team-archived');
      cy.contains('Archive XI (archived)').should('be.visible');
      cy.wait(`@teamPerformance-${id}`)
        .its('request.url')
        .should('include', '/team-performance/teams/team-archived?overs_limit=20');
    });

    it(`shows the private ${kind} report only after a requested as-of date`, () => {
      stubOrganization(kind, id);
      cy.intercept(
        'GET',
        `**/api/organizations/${id}/team-performance/teams/team-active/coach-report?as_of_date=*`,
        {
          readiness: {
            organization_id: id,
            team_id: 'team-active',
            as_of_date: '2026-05-01',
            required_history: 5,
            usable_prior_match_count: 5,
            remaining_match_count: 0,
            state: 'ready',
            usable_batting_match_count: 5,
            usable_bowling_match_count: 5,
            exclusion_counts: {},
          },
          sample_size: 5,
          completeness: 'unknown',
          recorded_delivery_rows: 85,
          batting: performance(id, 'team-active').batting,
          bowling: performance(id, 'team-active').bowling,
          matches: Array.from({ length: 5 }, (_, index) => ({
            ordinal: index + 1,
            played_date: `2026-04-0${index + 1}`,
            recorded_delivery_rows: 17,
            batting: performance(id, 'team-active').batting,
            bowling: performance(id, 'team-active').bowling,
          })),
          phase_unavailable_matches: 5,
          phases: [],
          observations: [],
        },
      ).as('coachReport');
      cy.get('input[aria-label="Recent form as-of date"]').type('2026-05-01');
      cy.get('table[aria-labelledby="report-trend-heading"]').should('not.exist');
      cy.contains('button', 'View report').click();
      cy.wait('@coachReport');
      cy.get('table[aria-labelledby="report-trend-heading"] tbody tr').should('have.length', 5);
      cy.contains('Phase positions are unavailable for some matches').should('be.visible');
      cy.get('select[aria-label="Team"]').select('team-archived');
      cy.get('table[aria-labelledby="report-trend-heading"]').should('not.exist');
    });

    it(`shows a bounded ${kind} five-match recorded form trend`, () => {
      stubOrganization(kind, id);
      cy.intercept(
        'GET',
        `**/api/organizations/${id}/team-performance/teams/team-active/recent-form?as_of_date=*`,
        {
          readiness: {
            organization_id: id,
            team_id: 'team-active',
            as_of_date: '2026-05-01',
            required_history: 5,
            usable_prior_match_count: 5,
            remaining_match_count: 0,
            state: 'ready',
            usable_batting_match_count: 5,
            usable_bowling_match_count: 5,
            exclusion_counts: { invalid_ledger: 1 },
          },
          sample_size: 5,
          completeness: 'unknown',
          recorded_delivery_rows: 85,
          batting: performance(id, 'team-active').batting,
          bowling: performance(id, 'team-active').bowling,
          matches: Array.from({ length: 5 }, (_, index) => ({
            ordinal: index + 1,
            played_date: `2026-04-0${index + 1}`,
            recorded_delivery_rows: 17,
            batting: performance(id, 'team-active').batting,
            bowling: performance(id, 'team-active').bowling,
          })),
        },
      ).as('recentForm');
      cy.get('input[aria-label="Recent form as-of date"]').type('2026-05-01');
      cy.wait('@recentForm');
      cy.wait('@defaultPhases');
      cy.contains('Sample size: 5').should('be.visible');
      cy.contains('Insufficient history for phase analysis').should('be.visible');
      cy.contains('invalid ledger: 1').should('be.visible');
      cy.get('table[aria-label="Recent Team form trend"] tbody tr').should('have.length', 5);
      cy.contains('Five-match aggregate').should('be.visible');
    });

    it(`shows the approved ${kind} analytical bands and unavailable coverage`, () => {
      stubOrganization(kind, id);
      cy.intercept(
        'GET',
        `**/api/organizations/${id}/team-performance/teams/team-active/phases?as_of_date=*`,
        {
          readiness: {
            organization_id: id,
            team_id: 'team-active',
            as_of_date: '2026-05-01',
            required_history: 5,
            usable_prior_match_count: 5,
            remaining_match_count: 0,
            state: 'ready',
            usable_batting_match_count: 5,
            usable_bowling_match_count: 5,
            exclusion_counts: {},
          },
          sample_size: 5,
          completeness: 'unknown',
          phase_unavailable_matches: 1,
          phases: [
            {
              name: 'opening',
              start_over: 1,
              end_over: 5,
              batting_observed_matches: 4,
              bowling_observed_matches: 4,
              batting_unavailable_matches: 1,
              bowling_unavailable_matches: 1,
              batting_recorded_rows: 20,
              bowling_recorded_rows: 20,
              batting: performance(id, 'team-active').batting,
              bowling: performance(id, 'team-active').bowling,
            },
            {
              name: 'middle',
              start_over: 6,
              end_over: 20,
              batting_observed_matches: 0,
              bowling_observed_matches: 0,
              batting_unavailable_matches: 5,
              bowling_unavailable_matches: 5,
              batting_recorded_rows: 0,
              bowling_recorded_rows: 0,
              batting: null,
              bowling: null,
            },
            {
              name: 'closing',
              start_over: 21,
              end_over: 25,
              batting_observed_matches: 0,
              bowling_observed_matches: 0,
              batting_unavailable_matches: 5,
              bowling_unavailable_matches: 5,
              batting_recorded_rows: 0,
              bowling_recorded_rows: 0,
              batting: null,
              bowling: null,
            },
          ],
        },
      ).as('phaseAnalysis');
      cy.get('input[aria-label="Recent form as-of date"]').type('2026-05-01');
      cy.wait('@phaseAnalysis');
      cy.wait('@defaultRecentForm');
      cy.contains('Analytical bands: opening 1–5, middle 6–20, closing 21–25').should('be.visible');
      cy.contains('Insufficient history:').should('be.visible');
      cy.contains('Matches with unavailable phase positions: 1').should('be.visible');
      cy.get('table[aria-label="Team batting phase analysis"] tbody tr').should('have.length', 3);
    });

    it(`shows unavailable access when the ${kind} pilot team listing is denied`, () => {
      cy.intercept('GET', `**/api/organizations/${id}`, {
        id,
        name: title,
        organization_type: kind,
        status: 'active',
        membership_role: 'coach',
        created_by_user_id: 'coach-a',
        created_at: timestamp,
        updated_at: timestamp,
      });
      const base = kind === 'school' ? 'schools' : 'clubs';
      cy.intercept('GET', `**/api/organizations/${id}/me`, {
        id: `membership-${id}`,
        organization_id: id,
        user_id: 'coach-a',
        role: 'coach',
        status: 'active',
        created_by_user_id: null,
        created_at: timestamp,
        updated_at: timestamp,
      });
      cy.intercept('GET', `**/api/organizations/${id}/entitlements`, {
        id: `entitlement-${id}`,
        organization_id: id,
        plan_key: `${kind}_free`,
        status: 'active',
        source: 'system',
        effective_from: timestamp,
        effective_until: null,
        capabilities: [],
        excluded_capabilities: [],
        created_at: timestamp,
        updated_at: timestamp,
      });
      cy.intercept('GET', `**/api/organizations/${id}/team-performance/teams`, {
        statusCode: 403,
        body: { detail: 'Team Performance is unavailable' },
      }).as(`deniedTeams-${id}`);
      cy.intercept('GET', `**/api/organizations/${id}/teams`, [
        {
          id: 'team-active',
          organization_id: id,
          name: 'First XI',
          status: 'active',
          home_ground: null,
          season: null,
          owner_user_id: null,
          coach_user_id: null,
          coach_name: null,
          created_at: timestamp,
          updated_at: timestamp,
        },
      ]);
      cy.visitWithAuth(`/${base}/${id}/team-performance`, 'free');
      cy.wait(`@deniedTeams-${id}`);
      cy.contains(
        'Team Performance is unavailable for this organization or your current access.',
      ).should('be.visible');
      cy.contains('Team batting').should('not.exist');
      cy.contains('Team runs').should('not.exist');
    });

    it(`clears displayed ${kind} aggregates after a later denied request`, () => {
      stubOrganization(kind, id);
      cy.wait(`@teamPerformance-${id}`);
      cy.contains('Team runs').parent().should('contain', '19');
      cy.contains('Team batting').should('be.visible');

      cy.intercept('GET', `**/api/organizations/${id}/team-performance/teams/**`, {
        statusCode: 403,
        body: { detail: 'Team Performance is unavailable' },
      }).as(`deniedPerformanceAfterDisplay-${id}`);
      cy.get('input[aria-label="Overs limit"]').clear().type('21');
      cy.wait(`@deniedPerformanceAfterDisplay-${id}`);
      cy.contains(
        'Team Performance is unavailable for this organization or your current access.',
      ).should('be.visible');
      cy.contains('Team batting').should('not.exist');
      cy.contains('Team runs').should('not.exist');
    });
  }
});

// Enabled only by the PostgreSQL acceptance fixture's isolated HTTP server.
(Cypress.env('trialLive') ? describe : describe.skip)('Live synthetic trial retained report', () => {
  it('reads the exhausted trial and retained report through the real API and keeps Free teams accessible', () => {
    const fixture = Cypress.env('trialLive');
    const base = fixture.kind === 'school' ? 'schools' : 'clubs';
    cy.visit(`/${base}/${fixture.organization}/team-performance`, {
      onBeforeLoad(win) { win.localStorage.setItem('cricksy_token', fixture.token); },
    });
    cy.contains('Games used: 3. Games remaining: 0.').should('be.visible');
    cy.intercept('GET', '**/team-performance/teams/*/trial/report').as('liveRetainedReport');
    cy.contains('button', 'View retained trial report').click();
    cy.get('table[aria-labelledby="report-trend-heading"]').should('be.visible');
    cy.contains('button', /^View report$/).should('not.exist');
    cy.get('[aria-labelledby="recent-form-heading"]').should('not.exist');
    cy.get('[aria-labelledby="phase-heading"]').should('not.exist');
    cy.wait('@liveRetainedReport').then(({ response }) => {
      expect(response?.statusCode).to.eq(200);
      const teamId = response?.body.readiness.team_id;
      cy.request({
        url: `http://127.0.0.1:8014/api/organizations/${fixture.organization}/team-performance/teams/${teamId}/coach-report?as_of_date=2026-12-01`,
        headers: { Authorization: `Bearer ${fixture.token}` },
        failOnStatusCode: false,
      }).its('status').should('eq', 403);
    });
    cy.contains('Activate eligible Team trial').should('not.exist');
  });
  it('keeps the real Free Teams page available after trial exhaustion', () => {
    const fixture = Cypress.env('trialLive');
    const base = fixture.kind === 'school' ? 'schools' : 'clubs';
    cy.visit(`/${base}/${fixture.organization}/teams`, {
      onBeforeLoad(win) { win.localStorage.setItem('cricksy_token', fixture.token); },
    });
    cy.contains('Synthetic adult').should('be.visible');
  });
});
