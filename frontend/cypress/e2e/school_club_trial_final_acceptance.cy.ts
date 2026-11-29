type FinalTrialFixture = {
  kind: 'school' | 'club';
  diagnostics?: boolean;
  api?: string;
  organization: string;
  team: string;
  opponent: string;
  tokens: Record<string, string>;
  control: string;
  controlKey: string;
  history: string[];
};

let API = 'http://127.0.0.1:8014';

// Enabled by the disposable PostgreSQL fixture, never by ordinary intercepted E2E.
(Cypress.env('trialFinal') ? describe : describe.skip)(
  'Final real School/Club trial acceptance',
  () => {
    let fixture: FinalTrialFixture;
    let prefix: string;
    let trial: string;
    let availability: string;
    const games: string[] = [];
    let retainedHash: string;
    let operation = 0;

    const request = (method: string, path: string, body?: object, actor = 'admin') =>
      cy.then(() =>
        cy.request({
          method,
          url: API + path,
          body,
          headers: { Authorization: `Bearer ${fixture.tokens[actor]}` },
          failOnStatusCode: false,
        }),
      );

    const control = (path: string, body: object = {}) =>
      cy.request({
        method: 'POST',
        url: fixture.control + path,
        body,
        headers: { 'X-Acceptance-Key': fixture.controlKey },
        timeout: 90000,
      });

    const visit = (path: string, actor = 'admin') =>
      cy.visit(path, {
        onBeforeLoad(win) {
          win.localStorage.setItem('cricksy_token', fixture.tokens[actor]);
        },
      });

    const renewSessions = () =>
      control('/sessions').then((response) => {
        fixture.tokens = response.body.tokens;
      });

    const waitForSnapshotFlag = (
      game: string,
      flag: 'is_game_over',
      remaining = 30,
    ): Cypress.Chainable =>
      request('GET', `/games/${game}/snapshot`).then((response) => {
        expect(response.status).to.eq(200);
        if (response.body[flag] === true) return;
        if (remaining === 0) {
          expect(response.body[flag], `server eventually reports ${flag}`).to.eq(true);
          return;
        }
        return cy.wait(500).then(() => waitForSnapshotFlag(game, flag, remaining - 1));
      });

    const showTrial = (used: number) => {
      visit(`${prefix}/team-performance`);
      cy.contains(`Games used: ${used}. Games remaining: ${3 - used}.`).should('be.visible');
    };

    const retainedReport = () => {
      cy.contains('button', 'View retained trial report').click();
      cy.wait('@retained').its('response.statusCode').should('eq', 200);
      cy.get('table[aria-labelledby="report-trend-heading"]').should('be.visible');
      cy.contains('button', /^View report$/).should('not.exist');
      cy.get('[aria-labelledby="recent-form-heading"]').should('not.exist');
      cy.get('[aria-labelledby="phase-heading"]').should('not.exist');
    };

    function createMatch(date: string) {
      renewSessions();
      const createdAlias = `created${++operation}`;
      cy.intercept('POST', '**/api/organizations/*/matches').as(createdAlias);
      visit(`${prefix}/matches/new`);
      cy.get('[data-testid="school-team-a"]').select(fixture.team);
      cy.get('[data-testid="school-team-b"]').select(fixture.opponent);
      for (const side of ['A', 'B']) {
        cy.get(`ul[aria-label="Team ${side} roster"] input[type=checkbox]:not(:disabled)`)
          .should('have.length', 11)
          .each((input) => cy.wrap(input).check());
      }
      cy.get('#captain-a').select(1);
      cy.get('#keeper-a').select(2);
      cy.get('#captain-b').select(1);
      cy.get('#keeper-b').select(2);
      cy.get('#match-type').select('limited');
      cy.get('#overs-limit').clear().type('25');
      cy.get('[data-testid="dls-enabled"]').should('not.be.checked');
      cy.get('[data-testid="create-school-match"]').should('not.be.disabled').click();
      return cy.wait(`@${createdAlias}`).then(({ response }) => {
        expect(response?.statusCode).to.eq(201);
        const game = String(response?.body.game_id);
        cy.location('pathname').should('eq', `/game/${game}/scoring`);
        expect(response?.body.team_a_id).to.eq(fixture.team);
        expect(response?.body.team_b_id).to.eq(fixture.opponent);
        return request('GET', `/games/${game}/team-performance-metadata`).then((metadata) => {
          expect(metadata.status).to.eq(200);
          // The product currently has no played-date confirmation UI. Use its real staff API.
          return request('PATCH', `/games/${game}/team-performance-metadata`, {
            expected_revision: metadata.body.metadata_revision,
            actual_played_date: date,
            reason: 'Synthetic adult acceptance staff confirms the played date before scoring',
          }).then((confirmed) => {
            expect(confirmed.status).to.eq(200);
            return {
              game,
              batters: response?.body.team_a_player_profile_ids as string[],
              bowlers: response?.body.team_b_player_profile_ids as string[],
            };
          });
        });
      });
    }

    function firstInnings(batters: string[], bowlers: string[]) {
      cy.get('[data-testid="scorer-striker-select"]').select(batters[0]);
      cy.get('[data-testid="scorer-nonstriker-select"]').select(batters[1]);
      cy.get('[data-testid="scorer-bowler-select"]').select(bowlers[0]);
      cy.wait('@inningsStart', { requestTimeout: 60000, responseTimeout: 60000 })
        .its('response.statusCode')
        .should('eq', 200);
      cy.wait('@overStart', { requestTimeout: 60000, responseTimeout: 60000 })
        .its('response.statusCode')
        .should('eq', 200);
      cy.get('[data-testid="gate-innings"]').should('not.exist');
      return 'inningsStart';
    }

    function nextOver() {
      // The scorer can open the modal after the delivery response resolves.
      cy.get('body').should((body) => {
        expect(
          body.find('[data-testid="modal-start-over"], [data-testid="btn-open-start-over"]').length,
          'the real scorer offers the next-over action',
        ).to.be.greaterThan(0);
      });
      cy.get('body').then((body) => {
        if (!body.find('[data-testid="modal-start-over"]').length) {
          cy.get('[data-testid="btn-open-start-over"]').click();
        }
      });
      cy.get('[data-testid="modal-start-over"]').should('be.visible');
      cy.get('[data-testid="select-next-over-bowler"] option:not(:disabled)').then((options) => {
        const value = [...options]
          .find((option) => (option as HTMLOptionElement).value)
          ?.getAttribute('value');
        expect(value, 'a legal bowler remains under the actual 25-over limits').to.be.a('string')
          .and.not.be.empty;
        cy.get('[data-testid="select-next-over-bowler"]').select(String(value));
      });
      cy.get('[data-testid="confirm-start-over"]').click();
      cy.wait('@overStart', { requestTimeout: 60000, responseTimeout: 60000 })
        .its('response.statusCode')
        .should('eq', 200);
      // The real operation also fetches/applies a snapshot before closing the modal.
      cy.get('[data-testid="modal-start-over"]', { timeout: 60000 }).should('not.exist');
    }

    function scoreInnings(fullSecond: boolean, inning: 1 | 2) {
      const count = inning === 1 || fullSecond ? 150 : 1;
      for (let ball = 0; ball < count; ball += 1) {
        if (ball && ball % 6 === 0) nextOver();
        const runs = inning === 1 ? (ball === 0 ? (fullSecond ? 4 : 1) : 0) : fullSecond ? 0 : 4;
        if (runs === 0) {
          // The production form resets to a dot after each submission.
          cy.get('[data-testid="delivery-run-0"]', { log: false }).should('have.class', 'active');
        } else {
          cy.get(`[data-testid="delivery-run-${runs}"]`, { log: false })
            .should('not.be.disabled')
            .click({ log: false, waitForAnimations: false, scrollBehavior: false });
        }
        cy.get('[data-testid="submit-delivery"]', { log: false })
          .should('not.be.disabled')
          .click({ log: false, waitForAnimations: false, scrollBehavior: false });
        cy.wait('@ball', { log: false })
          .its('response.statusCode', { log: false })
          .should('eq', 200);
      }
    }

    function naturalMatch(date: string, fullSecond = false) {
      return createMatch(date).then(({ game, batters, bowlers }) => {
        const inningsAlias = firstInnings(batters, bowlers);
        scoreInnings(fullSecond, 1);
        if (fullSecond) {
          renewSessions();
          visit(`/game/${game}/scoring`);
        }
        cy.get('[data-testid="gate-innings"]').should('be.visible');
        cy.get('body').then((body) => {
          if (!body.find('[data-testid="modal-start-innings"]').length) {
            cy.get('[data-testid="btn-open-start-innings"]').click();
          }
        });
        cy.get('[data-testid="select-next-striker"]').select(1);
        cy.get('[data-testid="select-next-nonstriker"]').select(2);
        cy.get('[data-testid="select-opening-bowler"]').select(1);
        cy.get('[data-testid="confirm-start-innings"]').click();
        cy.wait(`@${inningsAlias}`, { requestTimeout: 60000, responseTimeout: 60000 })
          .its('response.statusCode')
          .should('eq', 200);
        // Starting an innings also fetches its snapshot/ledger and starts the opening over.
        // Wait for that real operation before checking that delivery submission is enabled.
        cy.wait('@overStart', { requestTimeout: 60000, responseTimeout: 60000 })
          .its('response.statusCode')
          .should('eq', 200);
        cy.get('[data-testid="modal-start-innings"]', { timeout: 60000 }).should('not.exist');
        scoreInnings(fullSecond, 2);
        waitForSnapshotFlag(game, 'is_game_over');
        cy.get('[data-testid="submit-delivery"]').should('be.disabled');
        visit(`/view/${game}`);
        cy.get('[data-testid="scoreboard-result-banner"]').should('be.visible');
        request('GET', `/games/${game}/results`).its('status').should('eq', 200);
        return control('/checkpoint', { game_id: game, full_second: fullSecond }).then(
          (response) => {
            expect(response.body.legal_balls).to.deep.eq({ 1: 150, 2: fullSecond ? 150 : 1 });
            games.push(game);
            return game;
          },
        );
      });
    }

    beforeEach(() => {
      // Observe automatic setup before navigation; register each queue only once.
      cy.intercept('POST', '**/games/*/results', () => {
        throw new Error('Natural acceptance must never post a manually supplied result');
      });
      cy.intercept('POST', '**/games/*/deliveries').as('ball');
      cy.intercept('POST', '**/games/*/innings/start').as('inningsStart');
      cy.intercept('POST', '**/games/*/overs/start').as('overStart');
      cy.intercept('GET', '**/team-performance/teams/*/trial/report').as('retained');
    });

    before(() => {
      fixture = Cypress.env('trialFinal') as FinalTrialFixture;
      API = fixture.api ?? 'http://127.0.0.1:8014';
      prefix = `/${fixture.kind === 'school' ? 'schools' : 'clubs'}/${fixture.organization}`;
      trial = `/api/organizations/${fixture.organization}/team-performance/teams/${fixture.team}/trial`;
      availability = `/api/organizations/${fixture.organization}/team-performance/trial-availability`;
      games.push(...fixture.history);
      cy.viewport(1600, 1200);
    });

    (Cypress.env('trialFinal')?.diagnostics ? it : it.skip)(
      'keeps three created Game responses bound to their actual scoring route',
      () => {
        const createdGames: string[] = [];
        for (let ordinal = 0; ordinal < 3; ordinal += 1) {
          createMatch(`2026-11-${22 + ordinal}`).then(({ game }) => {
            expect(createdGames).not.to.include(game);
            createdGames.push(game);
            cy.location('pathname').should('eq', `/game/${game}/scoring`);
          });
        }
      },
    );

    (Cypress.env('trialFinal')?.diagnostics ? it : it.skip)(
      'keeps Submit disabled until the acknowledged over-start snapshot finishes',
      () => {
        for (let match = 0; match < 2; match += 1) {
          createMatch('2026-11-22').then(({ game, batters, bowlers }) => {
            firstInnings(batters, bowlers);
            for (let ball = 0; ball < 6; ball += 1) {
              cy.get('[data-testid="submit-delivery"]').should('not.be.disabled').click();
              cy.wait('@ball').its('response.statusCode').should('eq', 200);
            }
            cy.get('body').should((body) => {
              expect(
                body.find('[data-testid="modal-start-over"], [data-testid="btn-open-start-over"]')
                  .length,
              ).to.be.greaterThan(0);
            });
            cy.get('body').then((body) => {
              if (!body.find('[data-testid="modal-start-over"]').length)
                cy.get('[data-testid="btn-open-start-over"]').click();
            });
            cy.get('[data-testid="modal-start-over"]').should('be.visible');
            cy.get('[data-testid="select-next-over-bowler"] option:not(:disabled)').then(
              (options) => {
                const value = [...options]
                  .find((option) => (option as HTMLOptionElement).value)
                  ?.getAttribute('value');
                expect(value).to.be.a('string').and.not.be.empty;
                cy.get('[data-testid="select-next-over-bowler"]').select(String(value));
              },
            );
            const snapshotAlias = `delayedSnapshot${++operation}`;
            // Delay only the real response; keep its actual body and authorization.
            cy.intercept('GET', `**/games/${game}/snapshot`, (req) => {
              req.continue((res) => {
                res.setDelay(4000);
              });
            }).as(snapshotAlias);
            cy.get('[data-testid="confirm-start-over"]').click();
            cy.wait('@overStart', { requestTimeout: 60000, responseTimeout: 60000 })
              .its('response.statusCode')
              .should('eq', 200);
            cy.get('[data-testid="submit-delivery"]').should('be.disabled');
            cy.get('[data-testid="modal-start-over"]').should('be.visible');
            cy.wait(`@${snapshotAlias}`).its('response.statusCode').should('eq', 200);
            cy.get('[data-testid="modal-start-over"]').should('not.exist');
            cy.get('[data-testid="submit-delivery"]').should('not.be.disabled').click();
            cy.wait('@ball').its('response.statusCode').should('eq', 200);
          });
        }
      },
    );

    const acceptanceIt = Cypress.env('trialFinal')?.diagnostics ? it.skip : it;

    acceptanceIt(
      'scores a full prerequisite match and activates through authorized admin controls',
      () => {
        request('GET', trial).its('status').should('eq', 403);
        request('PUT', availability, {
          enabled: true,
          reason: 'Admin cannot enable trial availability',
        })
          .its('status')
          .should('eq', 403);
        request(
          'PUT',
          availability,
          { enabled: true, reason: 'Isolated synthetic final rehearsal' },
          'operator',
        )
          .its('status')
          .should('eq', 200);
        showTrial(0);
        cy.get('[aria-label="Venue timezone"]').clear().type('America/Barbados');
        cy.get('[aria-label="Trial activation reason"]').type(
          'Four verified Games must not activate',
        );
        cy.intercept('POST', '**/team-performance/teams/*/trial/activate').as('activate');
        cy.contains('button', 'Activate eligible Team trial').click();
        cy.wait('@activate').its('response.statusCode').should('eq', 409);
        cy.contains('Five verified prior matches are required').should('be.visible');

        control('/state', { now: '2026-11-22T17:00:00+00:00' });
        naturalMatch('2026-11-22', true);
        control('/state', { now: '2026-11-23T12:00:00+00:00' });
        showTrial(0);
        const activation = {
          venue_timezone: 'America/Barbados',
          reason: 'Synthetic permission check',
        };
        for (const role of ['coach', 'scorer', 'viewer']) {
          request('POST', trial + '/activate', activation, role)
            .its('status')
            .should('eq', 403);
        }
        cy.get('[aria-label="Venue timezone"]').clear().type('America/Barbados');
        cy.get('[aria-label="Trial activation reason"]').type(
          'Five verified Games; explicit administrator activation',
        );
        cy.contains('button', 'Activate eligible Team trial').click();
        cy.wait('@activate').then(({ request: sent, response }) => {
          expect(sent.url).to.contain(`/teams/${fixture.team}/trial/activate`);
          expect(response?.statusCode).to.eq(200);
        });
        cy.contains('State: active. Games used: 0. Games remaining: 3.').should('be.visible');
      },
    );

    for (let ordinal = 1; ordinal <= 3; ordinal += 1) {
      acceptanceIt(
        `scores premium Game ${ordinal} with exact recovery, claim and report evidence`,
        () => {
          cy.then(() => expect(games).to.have.length(5 + ordinal - 1));
          request('GET', trial).then((response) => {
            expect(response.status).to.eq(200);
            expect(response.body.state).to.eq('active');
            expect(response.body.games_used).to.eq(ordinal - 1);
          });
          control('/evidence').then((response) => {
            expect(response.body.pilot_grants).to.eq(0);
            expect(response.body.trial.claims).to.deep.eq(games.slice(5));
          });
          const fault = ordinal === 1 ? 'capture' : ordinal === 2 ? 'snapshot' : 'none';
          control('/state', { now: `2026-11-${23 + ordinal}T17:00:00+00:00`, fault });
          naturalMatch(`2026-11-${23 + ordinal}`);
          if (fault !== 'none') {
            request('GET', trial)
              .its('body.games_used')
              .should('eq', ordinal - 1);
            request(
              'GET',
              '/api/admin/team-performance/completion-recovery',
              undefined,
              'operator',
            ).then((response) => {
              expect(response.body.counts.failed).to.be.greaterThan(0);
              expect(response.body.oldest_pending_at).to.be.a('string');
            });
            control('/state', { fault: 'none' });
            if (ordinal === 1) {
              control('/evidence').then((before) => {
                control('/restart').then((restarted) =>
                  expect(restarted.body.pid).not.to.eq(restarted.body.previous_pid),
                );
                control('/evidence').then((after) =>
                  expect(after.body.proofs).to.deep.eq(before.body.proofs),
                );
              });
              request('GET', trial).its('body.games_used').should('eq', 0);
            }
            request(
              'POST',
              '/api/admin/team-performance/completion-recovery/reconcile',
              { reason: 'Recover verified evidence after synthetic failure/restart', limit: 50 },
              'operator',
            ).then((response) => {
              expect(response.status).to.eq(200);
              expect(response.body.failed).to.eq(0);
            });
          }
          showTrial(ordinal);
          retainedReport();
          control('/evidence').then((response) => {
            expect(response.body.pilot_grants).to.eq(0);
            expect(response.body.trial.activated_by_admin).to.eq(true);
            expect(response.body.trial.venue_timezone).to.eq('America/Barbados');
            expect(response.body.trial.activation_local_date).to.eq('2026-11-23');
            expect(
              new Date(response.body.trial.expires_at).getTime() -
                new Date(response.body.trial.activated_at).getTime(),
            ).to.eq(90 * 86400000);
            expect(response.body.trial.prerequisites).to.deep.eq(games.slice(0, 5));
            expect(response.body.trial.claims).to.deep.eq(games.slice(5, 5 + ordinal));
            expect(response.body.trial.snapshots[ordinal - 1].sources).to.deep.eq(
              games.slice(ordinal, ordinal + 5),
            );
            if (ordinal === 3) {
              retainedHash = response.body.trial.snapshots[2].hash;
              const finalProof = response.body.proofs.find(
                (proof: { game: string }) => proof.game === games[7],
              );
              expect(
                new Date(response.body.trial.report_access_until).getTime() -
                  new Date(finalProof.at).getTime(),
              ).to.eq(14 * 86400000);
            }
          });
          cy.then(() => request('POST', `/games/${games[games.length - 1]}/finalize`))
            .its('status')
            .should('eq', 200);
          request(
            'POST',
            '/api/admin/team-performance/completion-recovery/reconcile',
            { reason: 'Repeated reconciliation must not duplicate a valid claim', limit: 50 },
            'operator',
          );
          request('GET', trial).its('body.games_used').should('eq', ordinal);
        },
      );
    }

    acceptanceIt(
      'checks exhaustion, retention, revocation, Free scoring and immutable rollback',
      () => {
        cy.then(() => {
          expect(games).to.have.length(8);
          expect(retainedHash).to.be.a('string').and.not.be.empty;
        });
        request('GET', trial).then((response) => {
          expect(response.status).to.eq(200);
          expect(response.body.state).to.eq('exhausted');
          expect(response.body.games_used).to.eq(3);
        });
        request('GET', trial + '/report', undefined, 'viewer')
          .its('status')
          .should('eq', 403);
        request('GET', trial + '/report', undefined, 'foreign')
          .its('status')
          .should('eq', 404);
        request('GET', trial.replace('/trial', '/coach-report') + '?as_of_date=2026-11-27')
          .its('status')
          .should('eq', 403);

        control('/state', { now: '2026-12-09T17:00:00+00:00' });
        showTrial(3);
        retainedReport();
        request(
          'PUT',
          availability,
          { enabled: false, reason: 'Synthetic revocation rehearsal' },
          'operator',
        )
          .its('status')
          .should('eq', 200);
        request('GET', trial + '/report')
          .its('status')
          .should('eq', 403);
        createMatch('2026-11-27').then(({ game, batters, bowlers }) => {
          firstInnings(batters, bowlers);
          cy.get('[data-testid="delivery-run-0"]').click();
          cy.get('[data-testid="submit-delivery"]').should('not.be.disabled').click();
          cy.wait('@ball').its('response.statusCode').should('eq', 200);
          request(
            'PUT',
            availability,
            { enabled: true, reason: 'Recheck exact synthetic retention boundary' },
            'operator',
          );
          control('/state', { now: '2026-12-10T17:00:00+00:00' });
          request('GET', trial + '/report')
            .its('status')
            .should('eq', 403);
          request(
            'PUT',
            availability,
            { enabled: false, reason: 'Keep trials off during rollback rehearsal' },
            'operator',
          );
          control('/downgrade').its('body.history_preserved').should('eq', true);
          control('/rollback').its('body.history_preserved').should('eq', true);
          visit(`/game/${game}/scoring`);
          cy.get('[data-testid="delivery-run-0"]').click();
          cy.get('[data-testid="submit-delivery"]').should('not.be.disabled').click();
          cy.wait('@ball').its('response.statusCode').should('eq', 200);
          control('/restart');
          request('GET', `/api/organizations/${fixture.organization}/statistics/teams`)
            .its('status')
            .should('eq', 200);
          control('/evidence').then((response) => {
            expect(response.body.trial.claims).to.deep.eq(games.slice(5));
            expect(response.body.trial.snapshots[2].sources).to.deep.eq(games.slice(3, 8));
            expect(response.body.trial.snapshots[2].hash).to.eq(retainedHash);
          });
        });
        visit(`${prefix}/teams`);
        cy.contains('A Synthetic adult primary XI').should('be.visible');
      },
    );

    it('offers trial-only staff explicit Team selection without an independent pilot grant', () => {
      request(
        'PUT',
        availability,
        { enabled: true, reason: 'Synthetic multi-Team access check' },
        'operator',
      );
      request('GET', `/api/organizations/${fixture.organization}/teams`).then((response) => {
        expect(response.status).to.eq(200);
        expect(response.body.map((team: { id: string }) => team.id))
          .to.include(fixture.team)
          .and.include(fixture.opponent);
      });
      visit(`${prefix}/team-performance`);
      cy.get('select[aria-label="Team"]').should('be.visible').select(fixture.opponent);
    });
  },
);
