<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue';

import { useSchoolContext } from '@/composables/useSchoolContext';
import { getErrorMessage } from '@/services/api';
import {
  getOrganizationTeamPerformance,
  getOrganizationTeamRecentForm,
  getOrganizationTeamPhaseAnalysis,
  getOrganizationTeamCoachReport,
  listOrganizationTeamPerformanceTeams,
  listSchoolTeams,
  getOrganizationTeamTrialStatus,
  activateOrganizationTeamTrial,
  getOrganizationTeamTrialReport,
} from '@/services/schoolAdminApi';
import type {
  OrganizationTeamPerformance,
  OrganizationTeamRecentForm,
  OrganizationTeamPhaseAnalysis,
  OrganizationTeamCoachReport,
  OrganizationTeamPerformanceTeamOption,
  OrganizationTeamTrialStatus,
} from '@/types/schoolAdmin';

type ViewState =
  | 'unavailable_access'
  | 'loading'
  | 'no_team'
  | 'no_eligible_games'
  | 'no_usable_ledger'
  | 'usable_with_exclusions'
  | 'usable_recorded_data'
  | 'request_failure'
  | 'scope_too_large';

const { organizationId, organizationBasePath, terminology, canManageTeams: contextCanManageTeams, membership, organization } = useSchoolContext();
const canManageTeams = computed(() =>
  contextCanManageTeams.value &&
  membership.value?.organization_id === organizationId.value &&
  membership.value?.status === 'active' &&
  ['owner', 'admin', 'coach'].includes(membership.value.role) &&
  organization.value?.id === organizationId.value && organization.value.status === 'active',
);
const accessContext = computed(() => [
  organizationId.value, membership.value?.organization_id, membership.value?.role,
  membership.value?.status, organization.value?.id, organization.value?.status,
].join(':'));
// Listing Free Teams supplies selection scope, never pilot analytics authority.
const listedTeamsOrganizationId = ref('');
const teams = ref<OrganizationTeamPerformanceTeamOption[]>([]);
const selectedTeamId = ref('');
const oversLimit = ref(20);
const data = ref<OrganizationTeamPerformance | null>(null);
const asOfDate = ref('');
const recentForm = ref<OrganizationTeamRecentForm | null>(null);
const phaseAnalysis = ref<OrganizationTeamPhaseAnalysis | null>(null);
const coachReport = ref<OrganizationTeamCoachReport | null>(null);
const reportRequested = ref(false);
const reportRequestCount = ref(0);
const reportState = ref<
  | 'idle'
  | 'loading'
  | 'ready'
  | 'not_ready'
  | 'data_unavailable'
  | 'unavailable_access'
  | 'scope_too_large'
  | 'request_failure'
>('idle');
const reportError = ref('');
const trialStatus = ref<OrganizationTeamTrialStatus | null>(null);
const trialState = ref<'idle' | 'loading' | 'unavailable' | 'error'>('idle');
const trialError = ref('');
const trialVenueTimezone = ref('');
const trialReason = ref('');
const trialBusy = ref(false);
let trialGeneration = 0;
const phaseState = ref<
  | 'idle'
  | 'loading'
  | 'ready'
  | 'not_ready'
  | 'data_unavailable'
  | 'unavailable_access'
  | 'scope_too_large'
  | 'request_failure'
>('idle');
const phaseError = ref('');
const recentFormState = ref<
  | 'idle'
  | 'loading'
  | 'ready'
  | 'not_ready'
  | 'data_unavailable'
  | 'unavailable_access'
  | 'scope_too_large'
  | 'request_failure'
>('idle');
const recentFormError = ref('');
const state = ref<ViewState>('loading');
const error = ref('');
const teamsOrganizationId = ref('');
const pilotUnavailable = ref(false);
let teamGeneration = 0;
let requestGeneration = 0;
let formGeneration = 0;
let phaseGeneration = 0;
let reportGeneration = 0;
let retainedReportGeneration = 0;
const retainedReportDisplayed = ref(false);

function clearData() {
  data.value = null;
  error.value = '';
}

function formatOvers(balls: number): string {
  return `${Math.floor(balls / 6)}.${balls % 6}`;
}

function failureStatus(
  reason: unknown,
): 'unavailable_access' | 'scope_too_large' | 'request_failure' {
  const httpStatus = (reason as { status?: number } | null)?.status;
  if (httpStatus === 403 || httpStatus === 404) return 'unavailable_access';
  if (httpStatus === 413) return 'scope_too_large';
  return 'request_failure';
}

watch(
  [selectedTeamId, accessContext, canManageTeams],
  () => {
    requestGeneration += 1;
    formGeneration += 1;
    phaseGeneration += 1;
    reportGeneration += 1;
    retainedReportGeneration += 1;
    trialGeneration += 1;
    clearData();
    recentForm.value = null;
    phaseAnalysis.value = null;
    coachReport.value = null;
    retainedReportDisplayed.value = false;
    reportRequested.value = false;
    trialStatus.value = null;
    trialError.value = '';
    trialBusy.value = false;
  },
  { flush: 'sync' },
);

watch(
  [organizationId, canManageTeams, accessContext],
  async ([requestedOrganizationId, allowed]) => {
    const teamsRequestGeneration = ++teamGeneration;
    requestGeneration += 1;
    teams.value = [];
    selectedTeamId.value = '';
    teamsOrganizationId.value = '';
    listedTeamsOrganizationId.value = '';
    pilotUnavailable.value = false;
    clearData();
    if (!allowed || !requestedOrganizationId) {
      state.value = 'unavailable_access';
      return;
    }
    state.value = 'loading';
    try {
      const result = await listOrganizationTeamPerformanceTeams(requestedOrganizationId);
      if (
        teamsRequestGeneration !== teamGeneration ||
        requestedOrganizationId !== organizationId.value ||
        !canManageTeams.value
      ) {
        return;
      }
      teams.value = result;
      teamsOrganizationId.value = requestedOrganizationId;
      listedTeamsOrganizationId.value = requestedOrganizationId;
      selectedTeamId.value =
        result.find((team) => team.status === 'active')?.id ?? result[0]?.id ?? '';
      if (!result.length) state.value = 'no_team';
    } catch (reason) {
      if (
        teamsRequestGeneration !== teamGeneration ||
        requestedOrganizationId !== organizationId.value ||
        !canManageTeams.value
      ) {
        return;
      }
      if ((reason as { status?: number } | null)?.status === 403) {
        try {
          const freeTeams = await listSchoolTeams(requestedOrganizationId);
          if (teamsRequestGeneration !== teamGeneration || requestedOrganizationId !== organizationId.value || !canManageTeams.value)
            return;
          pilotUnavailable.value = true;
          listedTeamsOrganizationId.value = requestedOrganizationId;
          teams.value = freeTeams.filter((team) => team.organization_id === requestedOrganizationId && team.status === 'active').map((team) => ({ id: team.id, name: team.name, status: team.status }));
          selectedTeamId.value = teams.value.find((team) => team.status === 'active')?.id ?? '';
          state.value = 'unavailable_access';
          return;
        } catch {
          if (teamsRequestGeneration !== teamGeneration || requestedOrganizationId !== organizationId.value || !canManageTeams.value)
            return;
          // Keep the original non-disclosing pilot access state.
        }
      }
      state.value = failureStatus(reason);
      if (state.value === 'request_failure') error.value = getErrorMessage(reason);
    }
  },
  { immediate: true },
);

watch(
  [organizationId, canManageTeams, selectedTeamId, oversLimit],
  async ([requestedOrganizationId, allowed, requestedTeamId, requestedOvers]) => {
    const analyticsRequestGeneration = ++requestGeneration;
    clearData();
    if (!allowed || !requestedOrganizationId) {
      state.value = 'unavailable_access';
      return;
    }
    if (pilotUnavailable.value) {
      state.value = 'unavailable_access';
      return;
    }
    if (teamsOrganizationId.value !== requestedOrganizationId) {
      state.value = 'loading';
      return;
    }
    if (!requestedTeamId) {
      state.value = 'no_team';
      return;
    }
    if (!Number.isInteger(requestedOvers) || requestedOvers < 1 || requestedOvers > 120) {
      state.value = 'request_failure';
      error.value = 'Choose an overs limit from 1 to 120.';
      return;
    }
    state.value = 'loading';
    try {
      const result = await getOrganizationTeamPerformance(
        requestedOrganizationId,
        requestedTeamId,
        requestedOvers,
      );
      if (
        analyticsRequestGeneration !== requestGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedOvers !== oversLimit.value ||
        !canManageTeams.value
      ) {
        return;
      }
      data.value = result;
      state.value = result.coverage.status;
    } catch (reason) {
      if (
        analyticsRequestGeneration !== requestGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedOvers !== oversLimit.value ||
        !canManageTeams.value
      ) {
        return;
      }
      state.value = failureStatus(reason);
      if (state.value === 'request_failure') error.value = getErrorMessage(reason);
    }
  },
  { immediate: true },
);

watch(
  [organizationId, canManageTeams, selectedTeamId, asOfDate],
  async ([requestedOrganizationId, allowed, requestedTeamId, requestedDate]) => {
    const generation = ++formGeneration;
    recentForm.value = null;
    recentFormError.value = '';
    if (!allowed || !requestedOrganizationId) {
      recentFormState.value = 'unavailable_access';
      return;
    }
    if (
      !requestedTeamId ||
      !requestedDate ||
      teamsOrganizationId.value !== requestedOrganizationId
    ) {
      recentFormState.value = 'idle';
      return;
    }
    recentFormState.value = 'loading';
    try {
      const result = await getOrganizationTeamRecentForm(
        requestedOrganizationId,
        requestedTeamId,
        requestedDate,
      );
      if (
        generation !== formGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedDate !== asOfDate.value ||
        !canManageTeams.value
      )
        return;
      recentForm.value = result;
      recentFormState.value =
        result.readiness.state === 'data_unavailable' &&
        result.readiness.exclusion_counts.scope_too_large
          ? 'scope_too_large'
          : result.readiness.state;
    } catch (reason) {
      if (
        generation !== formGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedDate !== asOfDate.value ||
        !canManageTeams.value
      )
        return;
      recentFormState.value = failureStatus(reason);
      if (recentFormState.value === 'request_failure')
        recentFormError.value = getErrorMessage(reason);
    }
  },
  { immediate: true },
);

watch(
  [organizationId, canManageTeams, selectedTeamId, asOfDate],
  async ([requestedOrganizationId, allowed, requestedTeamId, requestedDate]) => {
    const generation = ++phaseGeneration;
    phaseAnalysis.value = null;
    phaseError.value = '';
    if (!allowed || !requestedOrganizationId) {
      phaseState.value = 'unavailable_access';
      return;
    }
    if (
      !requestedTeamId ||
      !requestedDate ||
      teamsOrganizationId.value !== requestedOrganizationId
    ) {
      phaseState.value = 'idle';
      return;
    }
    phaseState.value = 'loading';
    try {
      const result = await getOrganizationTeamPhaseAnalysis(
        requestedOrganizationId,
        requestedTeamId,
        requestedDate,
      );
      if (
        generation !== phaseGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedDate !== asOfDate.value ||
        !canManageTeams.value
      )
        return;
      phaseAnalysis.value = result;
      phaseState.value =
        result.readiness.state === 'data_unavailable' &&
        result.readiness.exclusion_counts.scope_too_large
          ? 'scope_too_large'
          : result.readiness.state;
    } catch (reason) {
      if (
        generation !== phaseGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedDate !== asOfDate.value ||
        !canManageTeams.value
      )
        return;
      phaseState.value = failureStatus(reason);
      if (phaseState.value === 'request_failure') phaseError.value = getErrorMessage(reason);
    }
  },
  { immediate: true },
);

watch(
  [organizationId, canManageTeams, selectedTeamId, asOfDate],
  () => {
    reportGeneration += 1;
    reportRequested.value = false;
  },
  { flush: 'sync' },
);

watch(
  [organizationId, canManageTeams, selectedTeamId, asOfDate, reportRequested, reportRequestCount],
  async ([requestedOrganizationId, allowed, requestedTeamId, requestedDate, requested]) => {
    const generation = ++reportGeneration;
    if (requested) retainedReportDisplayed.value = false;
    coachReport.value = null;
    reportError.value = '';
    if (!allowed || !requestedOrganizationId) {
      reportState.value = 'unavailable_access';
      return;
    }
    if (
      !requested ||
      !requestedTeamId ||
      !requestedDate ||
      teamsOrganizationId.value !== requestedOrganizationId
    ) {
      reportState.value = 'idle';
      return;
    }
    reportState.value = 'loading';
    try {
      const result = await getOrganizationTeamCoachReport(
        requestedOrganizationId,
        requestedTeamId,
        requestedDate,
      );
      if (
        generation !== reportGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedDate !== asOfDate.value ||
        !canManageTeams.value ||
        !reportRequested.value
      )
        return;
      coachReport.value = result;
      reportState.value =
        result.readiness.state === 'data_unavailable' &&
        result.readiness.exclusion_counts.scope_too_large
          ? 'scope_too_large'
          : result.readiness.state;
    } catch (reason) {
      if (
        generation !== reportGeneration ||
        requestedOrganizationId !== organizationId.value ||
        requestedTeamId !== selectedTeamId.value ||
        requestedDate !== asOfDate.value ||
        !canManageTeams.value ||
        !reportRequested.value
      )
        return;
      reportState.value = failureStatus(reason);
      if (reportState.value === 'request_failure') reportError.value = getErrorMessage(reason);
    }
  },
  { immediate: true },
);

watch(
  [organizationId, canManageTeams, selectedTeamId],
  async ([requestedOrganizationId, allowed, requestedTeamId]) => {
    const generation = ++trialGeneration;
    trialStatus.value = null;
    trialError.value = '';
    trialVenueTimezone.value = '';
    trialReason.value = '';
    if (!allowed || !requestedOrganizationId || !requestedTeamId) {
      trialState.value = 'idle';
      return;
    }
    trialState.value = 'loading';
    try {
      const result = await getOrganizationTeamTrialStatus(requestedOrganizationId, requestedTeamId);
      if (generation !== trialGeneration || requestedOrganizationId !== organizationId.value || requestedTeamId !== selectedTeamId.value)
        return;
      trialStatus.value = result;
      trialState.value = 'idle';
    } catch (reason) {
      if (generation !== trialGeneration || requestedOrganizationId !== organizationId.value || requestedTeamId !== selectedTeamId.value)
        return;
      trialState.value = failureStatus(reason) === 'unavailable_access' ? 'unavailable' : 'error';
      if (trialState.value === 'error') trialError.value = getErrorMessage(reason);
    }
  },
  { immediate: true },
);

function canDisplayRetainedReport(requestedOrganizationId: string, requestedTeamId: string): boolean {
  return (
    requestedOrganizationId === organizationId.value &&
    requestedTeamId === selectedTeamId.value &&
    canManageTeams.value &&
    membership.value?.organization_id === requestedOrganizationId &&
    membership.value?.status === 'active' &&
    ['owner', 'admin', 'coach'].includes(membership.value.role) &&
    organization.value?.id === requestedOrganizationId &&
    organization.value.status === 'active' &&
    teams.value.some((team) => team.id === requestedTeamId && team.status === 'active') &&
    !!trialStatus.value &&
    trialStatus.value.games_used > 0 &&
    ['active', 'exhausted'].includes(trialStatus.value.state)
  );
}

watch(
  [
    organizationId, selectedTeamId, canManageTeams, membership, organization,
    () => membership.value?.organization_id,
    () => membership.value?.role,
    () => membership.value?.status,
    () => organization.value?.id,
    () => organization.value?.status,
    () => teams.value.find((team) => team.id === selectedTeamId.value)?.status,
    () => trialStatus.value?.state,
    () => trialStatus.value?.games_used,
  ],
  () => {
    retainedReportGeneration += 1;
    if (retainedReportDisplayed.value && !canDisplayRetainedReport(organizationId.value, selectedTeamId.value)) {
      retainedReportDisplayed.value = false;
      coachReport.value = null;
      reportState.value = 'unavailable_access';
    }
  },
  { flush: 'sync' },
);

async function activateSelectedTeamTrial() {
  if (!canManageTeams.value || !selectedTeamId.value || trialBusy.value) return;
  const organization = organizationId.value;
  const team = selectedTeamId.value;
  const generation = ++trialGeneration;
  trialBusy.value = true;
  trialError.value = '';
  try {
    const result = await activateOrganizationTeamTrial(
      organization, team, trialVenueTimezone.value, trialReason.value,
    );
    if (generation === trialGeneration && canManageTeams.value && organization === organizationId.value && team === selectedTeamId.value) {
      trialStatus.value = result;
      trialState.value = 'idle';
    }
  } catch (reason) {
    if (generation === trialGeneration && canManageTeams.value && organization === organizationId.value && team === selectedTeamId.value)
      trialError.value = getErrorMessage(reason);
  } finally {
    if (generation === trialGeneration) trialBusy.value = false;
  }
}

async function viewRetainedTrialReport() {
  if (!organizationId.value || !selectedTeamId.value) return;
  const organization = organizationId.value;
  const team = selectedTeamId.value;
  if (!canDisplayRetainedReport(organization, team)) return;
  const generation = ++retainedReportGeneration;
  retainedReportDisplayed.value = false;
  coachReport.value = null;
  trialError.value = '';
  try {
    const result = await getOrganizationTeamTrialReport(organization, team);
    if (generation === retainedReportGeneration && canDisplayRetainedReport(organization, team)) {
      coachReport.value = result;
      reportState.value = result.readiness.state;
      retainedReportDisplayed.value = true;
    }
  } catch (reason) {
    if (generation === retainedReportGeneration && canDisplayRetainedReport(organization, team))
      trialError.value = getErrorMessage(reason);
  }
}

onBeforeUnmount(() => {
  teamGeneration += 1;
  requestGeneration += 1;
  formGeneration += 1;
  phaseGeneration += 1;
  reportGeneration += 1;
  retainedReportGeneration += 1;
  retainedReportDisplayed.value = false;
  trialGeneration += 1;
  trialStatus.value = null;
  clearData();
  recentForm.value = null;
  phaseAnalysis.value = null;
  coachReport.value = null;
  teams.value = [];
});
</script>

<template>
  <section class="panel" aria-labelledby="team-performance-heading">
    <header>
      <p class="eyebrow">{{ terminology.kindLabel }} staff workspace</p>
      <h2 id="team-performance-heading">Team Performance</h2>
      <p>Read-only batting and bowling aggregates from recorded limited-overs deliveries.</p>
    </header>

    <p class="boundary-note">
      Based on recorded delivery data. Historical completeness has not been verified.
    </p>

    <p v-if="state === 'unavailable_access'" class="notice error" role="alert">
      Team Performance is unavailable for this organization or your current access.
    </p>
    <p v-else-if="state === 'loading'" role="status">Loading Team Performance…</p>
    <p v-else-if="state === 'request_failure'" class="notice error" role="alert">{{ error }}</p>
    <p v-else-if="state === 'scope_too_large'" class="notice error" role="alert">
      This complete recorded-history scope is too large to analyze in one request. No games were
      omitted; contact your organization operator for guidance.
    </p>
    <p v-else-if="state === 'no_team'" class="notice">
      No persistent Teams are available in this organization.
    </p>

    <template v-if="canManageTeams && listedTeamsOrganizationId === organizationId">
      <div class="scope-controls">
        <label>
          Team
          <select v-model="selectedTeamId" aria-label="Team">
            <option v-for="team in teams" :key="team.id" :value="team.id">
              {{ team.name }}{{ team.status === 'archived' ? ' (archived)' : '' }}
            </option>
          </select>
        </label>
        <label v-if="teamsOrganizationId === organizationId">
          Overs limit
          <input
            v-model.number="oversLimit"
            aria-label="Overs limit"
            type="number"
            min="1"
            max="120"
            step="1"
          />
        </label>
      </div>
    </template>

    <section v-if="canManageTeams && selectedTeamId" class="coverage" aria-labelledby="trial-heading">
      <h3 id="trial-heading">Three-game Team trial</h3>
      <p v-if="trialState === 'loading'" role="status">Loading trial status…</p>
      <p v-else-if="trialState === 'unavailable'" role="status">Trial status is unavailable for this Team or organization.</p>
      <p v-else-if="trialState === 'error'" role="alert">{{ trialError }}</p>
      <template v-if="trialStatus">
        <p role="status">State: {{ trialStatus.state }}. Games used: {{ trialStatus.games_used }}. Games remaining: {{ trialStatus.games_remaining }}.</p>
        <p v-if="trialStatus.expires_at">Trial expires: {{ trialStatus.expires_at }}.</p>
        <p v-if="trialStatus.report_access_until">Retained report available until: {{ trialStatus.report_access_until }}.</p>
        <form
          v-if="trialStatus.state === 'not_started' && ['owner', 'admin'].includes(membership?.role || '')"
          @submit.prevent="activateSelectedTeamTrial"
        >
          <label>Confirmed venue IANA timezone
            <input v-model.trim="trialVenueTimezone" aria-label="Venue timezone" required placeholder="America/Barbados" />
          </label>
          <label>Activation reason
            <input v-model.trim="trialReason" aria-label="Trial activation reason" required />
          </label>
          <button type="submit" :disabled="trialBusy">Activate eligible Team trial</button>
        </form>
        <button
          v-if="canDisplayRetainedReport(organizationId, selectedTeamId)"
          type="button"
          @click="viewRetainedTrialReport"
        >View retained trial report</button>
      </template>
      <p v-if="trialError" role="alert">{{ trialError }}</p>
    </section>

    <p v-if="state === 'no_eligible_games'" class="notice" role="status">
      No eligible official completed limited-overs games match this Team and overs limit.
    </p>
    <p v-else-if="state === 'no_usable_ledger'" class="notice" role="status">
      Eligible games exist, but no usable batting or bowling delivery ledger is available.
    </p>
    <template v-if="data">
      <div
        v-if="state === 'usable_with_exclusions' || state === 'usable_recorded_data'"
        class="cards"
      >
        <section
          v-if="data.coverage.usable_batting_innings > 0"
          class="metric-card"
          aria-labelledby="batting-heading"
        >
          <h3 id="batting-heading">Team batting</h3>
          <dl>
            <dt>Team runs</dt>
            <dd>{{ data.batting.team_runs }}</dd>
            <dt>Bat runs</dt>
            <dd>{{ data.batting.bat_runs }}</dd>
            <dt>Wickets lost</dt>
            <dd>{{ data.batting.wickets_lost }}</dd>
            <dt>Legal balls (overs)</dt>
            <dd>{{ data.batting.legal_balls }} ({{ formatOvers(data.batting.legal_balls) }})</dd>
            <dt>Run rate</dt>
            <dd>{{ data.batting.run_rate ?? '—' }}</dd>
            <dt>Legal dots</dt>
            <dd>{{ data.batting.legal_dots }}</dd>
            <dt>Wides / no-ball penalties</dt>
            <dd>{{ data.batting.wides }} / {{ data.batting.no_ball_penalties }}</dd>
            <dt>Byes / leg-byes</dt>
            <dd>{{ data.batting.byes }} / {{ data.batting.leg_byes }}</dd>
            <dt>Recorded fours / sixes</dt>
            <dd>{{ data.batting.fours }} / {{ data.batting.sixes }}</dd>
            <dt>Team runs per wicket</dt>
            <dd>{{ data.batting.runs_per_wicket ?? '—' }}</dd>
          </dl>
        </section>
        <section
          v-if="data.coverage.usable_bowling_innings > 0"
          class="metric-card"
          aria-labelledby="bowling-heading"
        >
          <h3 id="bowling-heading">Team bowling</h3>
          <dl>
            <dt>Opposition team runs conceded</dt>
            <dd>{{ data.bowling.opposition_team_runs }}</dd>
            <dt>Bowler-charged runs</dt>
            <dd>{{ data.bowling.bowler_charged_runs }}</dd>
            <dt>Legal balls (overs)</dt>
            <dd>{{ data.bowling.legal_balls }} ({{ formatOvers(data.bowling.legal_balls) }})</dd>
            <dt>Team concession rate</dt>
            <dd>{{ data.bowling.team_concession_rate ?? '—' }}</dd>
            <dt>Bowling economy</dt>
            <dd>{{ data.bowling.bowling_economy ?? '—' }}</dd>
            <dt>Team wickets</dt>
            <dd>{{ data.bowling.team_wickets }}</dd>
            <dt>Bowler-credited wickets</dt>
            <dd>{{ data.bowling.bowler_credited_wickets }}</dd>
            <dt>Legal dots</dt>
            <dd>{{ data.bowling.legal_dots }}</dd>
            <dt>Wides / no-ball penalties</dt>
            <dd>{{ data.bowling.wides }} / {{ data.bowling.no_ball_penalties }}</dd>
            <dt>Byes / leg-byes</dt>
            <dd>{{ data.bowling.byes }} / {{ data.bowling.leg_byes }}</dd>
          </dl>
        </section>
      </div>

      <section class="coverage" aria-labelledby="coverage-heading">
        <h3 id="coverage-heading">Recorded-data coverage</h3>
        <dl>
          <dt>Eligible / included games</dt>
          <dd>{{ data.coverage.eligible_games }} / {{ data.coverage.included_games }}</dd>
          <dt>Usable batting innings</dt>
          <dd>{{ data.coverage.usable_batting_innings }}</dd>
          <dt>Usable bowling innings</dt>
          <dd>{{ data.coverage.usable_bowling_innings }}</dd>
          <dt>Used / observed delivery rows</dt>
          <dd>
            {{ data.coverage.used_delivery_rows }} / {{ data.coverage.observed_delivery_rows }}
          </dd>
          <dt>Excluded games / innings</dt>
          <dd>{{ data.coverage.excluded_games }} / {{ data.coverage.excluded_innings }}</dd>
          <dt>Ordinary cohort exclusions</dt>
          <dd>{{ data.coverage.cohort_excluded_games }}</dd>
          <dt>No-ledger games</dt>
          <dd>{{ data.coverage.no_ledger_games }}</dd>
          <dt>Invalid/missing-data games / innings</dt>
          <dd>{{ data.coverage.invalid_data_games }} / {{ data.coverage.invalid_data_innings }}</dd>
        </dl>
        <ul
          v-if="Object.keys(data.coverage.cohort_exclusion_counts).length"
          class="warnings"
          aria-label="Ordinary cohort exclusions"
        >
          <li v-for="(count, code) in data.coverage.cohort_exclusion_counts" :key="code">
            {{ code.replace(/_/g, ' ') }}: {{ count }}
          </li>
        </ul>
        <ul
          v-if="Object.keys(data.coverage.warning_counts).length"
          class="warnings"
          aria-label="Recorded-data validation warnings"
        >
          <li v-for="(count, code) in data.coverage.warning_counts" :key="code">
            {{ code.replace(/_/g, ' ') }}: {{ count }}
          </li>
        </ul>
        <p v-if="data.coverage.cohort_excluded_games" class="notice">
          Games outside the selected format or cohort are counted separately.
        </p>
        <p v-if="Object.keys(data.coverage.warning_counts).length" class="notice">
          Recorded-data validation warnings are listed above; data availability is reported
          separately.
        </p>
        <p
          v-if="data.coverage.eligible_games > 0 && data.coverage.usable_batting_innings === 0"
          class="notice"
          role="status"
        >
          No usable batting data.
        </p>
        <p
          v-if="data.coverage.eligible_games > 0 && data.coverage.usable_bowling_innings === 0"
          class="notice"
          role="status"
        >
          No usable bowling data.
        </p>
      </section>
    </template>

    <section
      v-if="canManageTeams && teamsOrganizationId === organizationId"
      class="coverage"
      aria-labelledby="recent-form-heading"
    >
      <h3 id="recent-form-heading">Recent 25-over Team form</h3>
      <p>
        Choose an exclusive venue-local as-of date. Only five prior, verified original 25-over
        matches can form a trend.
      </p>
      <label
        >As-of date <input v-model="asOfDate" type="date" aria-label="Recent form as-of date"
      /></label>
      <p v-if="recentFormState === 'idle'" role="status">
        Choose an as-of date to check five-match readiness.
      </p>
      <p v-else-if="recentFormState === 'loading'" role="status">Loading recent form…</p>
      <p v-else-if="recentFormState === 'unavailable_access'" role="alert">
        Recent form is unavailable for your current access.
      </p>
      <p v-else-if="recentFormState === 'scope_too_large'" role="alert">
        Recent form scope exceeds the safe workload limit; no trend is shown.
      </p>
      <p v-else-if="recentFormState === 'request_failure'" role="alert">{{ recentFormError }}</p>
      <template v-if="recentForm">
        <p>
          Usable prior matches: {{ recentForm.readiness.usable_prior_match_count }} /
          {{ recentForm.readiness.required_history }}. Sample size: {{ recentForm.sample_size }}.
          Historical completeness: unknown.
        </p>
        <p v-if="recentFormState === 'not_ready'" role="status">
          Insufficient history: {{ recentForm.readiness.remaining_match_count }} more usable prior
          matches needed.
        </p>
        <p v-else-if="recentFormState === 'data_unavailable'" role="status">
          Chronology or evidence is unavailable; no five-match trend can be shown.
        </p>
        <ul class="warnings" aria-label="Recent form coverage">
          <li
            v-for="(count, code) in recentForm.readiness.exclusion_counts"
            v-show="count > 0"
            :key="code"
          >
            {{ code.replace(/_/g, ' ') }}: {{ count }}
          </li>
        </ul>
        <template v-if="recentFormState === 'ready' && recentForm.batting && recentForm.bowling">
          <p>
            Five matches, oldest to newest. Rates use summed runs and legal balls. Based on recorded
            delivery data; historical completeness has not been verified.
          </p>
          <div class="trend-scroll">
            <table aria-label="Recent Team form trend">
              <thead>
                <tr>
                  <th>Match</th>
                  <th>Played date</th>
                  <th>Recorded rows</th>
                  <th>Batting runs</th>
                  <th>Wickets lost</th>
                  <th>Batting balls</th>
                  <th>Run rate</th>
                  <th>Batting dot %</th>
                  <th>Recorded 4s / 6s</th>
                  <th>Runs conceded</th>
                  <th>Team wickets</th>
                  <th>Bowling balls</th>
                  <th>Economy</th>
                  <th>Bowling dot %</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="match in recentForm.matches" :key="match.ordinal">
                  <th>{{ match.ordinal }}</th>
                  <td>{{ match.played_date }}</td>
                  <td>{{ match.recorded_delivery_rows }}</td>
                  <td>{{ match.batting.team_runs }}</td>
                  <td>{{ match.batting.wickets_lost }}</td>
                  <td>{{ match.batting.legal_balls }}</td>
                  <td>{{ match.batting.run_rate ?? '—' }}</td>
                  <td>{{ match.batting.legal_dot_percentage ?? '—' }}</td>
                  <td>{{ match.batting.fours }} / {{ match.batting.sixes }}</td>
                  <td>{{ match.bowling.opposition_team_runs }}</td>
                  <td>{{ match.bowling.team_wickets }}</td>
                  <td>{{ match.bowling.legal_balls }}</td>
                  <td>{{ match.bowling.bowling_economy ?? '—' }}</td>
                  <td>{{ match.bowling.legal_dot_percentage ?? '—' }}</td>
                </tr>
              </tbody>
              <tfoot>
                <tr>
                  <th colspan="2">Five-match aggregate</th>
                  <td>{{ recentForm.recorded_delivery_rows }}</td>
                  <td>{{ recentForm.batting.team_runs }}</td>
                  <td>{{ recentForm.batting.wickets_lost }}</td>
                  <td>{{ recentForm.batting.legal_balls }}</td>
                  <td>{{ recentForm.batting.run_rate ?? '—' }}</td>
                  <td>{{ recentForm.batting.legal_dot_percentage ?? '—' }}</td>
                  <td>{{ recentForm.batting.fours }} / {{ recentForm.batting.sixes }}</td>
                  <td>{{ recentForm.bowling.opposition_team_runs }}</td>
                  <td>{{ recentForm.bowling.team_wickets }}</td>
                  <td>{{ recentForm.bowling.legal_balls }}</td>
                  <td>{{ recentForm.bowling.bowling_economy ?? '—' }}</td>
                  <td>{{ recentForm.bowling.legal_dot_percentage ?? '—' }}</td>
                </tr>
              </tfoot>
            </table>
          </div>
        </template>
      </template>
    </section>

    <section
      v-if="canManageTeams && teamsOrganizationId === organizationId"
      class="coverage"
      aria-labelledby="phase-heading"
    >
      <h3 id="phase-heading">25-over Team phase analysis</h3>
      <p>
        Analytical bands: opening 1–5, middle 6–20, closing 21–25. These are not official powerplay
        rules. Only explicitly positioned recorded deliveries are attributed.
      </p>
      <p v-if="phaseState === 'idle'" role="status">
        Choose the as-of date above to check phase evidence.
      </p>
      <p v-else-if="phaseState === 'loading'" role="status">Loading phase analysis…</p>
      <p v-else-if="phaseState === 'unavailable_access'" role="alert">
        Phase analysis is unavailable for your current access.
      </p>
      <p v-else-if="phaseState === 'scope_too_large'" role="alert">
        Phase analysis scope exceeds the safe workload limit.
      </p>
      <p v-else-if="phaseState === 'request_failure'" role="alert">{{ phaseError }}</p>
      <template v-if="phaseAnalysis">
        <p>
          Usable prior matches: {{ phaseAnalysis.readiness.usable_prior_match_count }} /
          {{ phaseAnalysis.readiness.required_history }}. Five-match sample:
          {{ phaseAnalysis.sample_size }}. Historical completeness: unknown.
        </p>
        <p v-if="phaseState === 'not_ready'" role="status">
          Insufficient history for phase analysis:
          {{ phaseAnalysis.readiness.remaining_match_count }} more usable matches needed.
        </p>
        <p v-else-if="phaseState === 'data_unavailable'" role="status">
          Chronology or evidence is unavailable; no phase analysis is shown.
        </p>
        <template v-if="phaseState === 'ready'">
          <p>
            Matches with unavailable phase positions: {{ phaseAnalysis.phase_unavailable_matches }}.
            A blank phase means unavailable evidence; observed zero is shown as 0. Unplayed overs
            are not inferred.
          </p>
          <div class="trend-scroll">
            <table aria-label="Team batting phase analysis">
              <thead>
                <tr>
                  <th>Batting band</th>
                  <th>Observed matches</th>
                  <th>Unavailable matches</th>
                  <th>Recorded rows</th>
                  <th>Runs</th>
                  <th>Wickets</th>
                  <th>Legal balls</th>
                  <th>Run rate</th>
                  <th>Dot %</th>
                  <th>Recorded 4s / 6s</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="phase in phaseAnalysis.phases" :key="phase.name">
                  <th>{{ phase.name }} ({{ phase.start_over }}–{{ phase.end_over }})</th>
                  <td>{{ phase.batting_observed_matches }}</td>
                  <td>{{ phase.batting_unavailable_matches }}</td>
                  <td>{{ phase.batting_recorded_rows }}</td>
                  <td>{{ phase.batting?.team_runs ?? 'Unavailable' }}</td>
                  <td>{{ phase.batting?.wickets_lost ?? '—' }}</td>
                  <td>{{ phase.batting?.legal_balls ?? '—' }}</td>
                  <td>{{ phase.batting?.run_rate ?? '—' }}</td>
                  <td>{{ phase.batting?.legal_dot_percentage ?? '—' }}</td>
                  <td>
                    {{ phase.batting ? `${phase.batting.fours} / ${phase.batting.sixes}` : '—' }}
                  </td>
                </tr>
              </tbody>
            </table>
            <table aria-label="Team bowling phase analysis">
              <thead>
                <tr>
                  <th>Bowling band</th>
                  <th>Observed matches</th>
                  <th>Unavailable matches</th>
                  <th>Recorded rows</th>
                  <th>Opposition runs</th>
                  <th>Bowler-charged runs</th>
                  <th>Team / bowler wickets</th>
                  <th>Legal balls</th>
                  <th>Economy</th>
                  <th>Dot %</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="phase in phaseAnalysis.phases" :key="phase.name">
                  <th>{{ phase.name }} ({{ phase.start_over }}–{{ phase.end_over }})</th>
                  <td>{{ phase.bowling_observed_matches }}</td>
                  <td>{{ phase.bowling_unavailable_matches }}</td>
                  <td>{{ phase.bowling_recorded_rows }}</td>
                  <td>{{ phase.bowling?.opposition_team_runs ?? 'Unavailable' }}</td>
                  <td>{{ phase.bowling?.bowler_charged_runs ?? '—' }}</td>
                  <td>
                    {{
                      phase.bowling
                        ? `${phase.bowling.team_wickets} / ${phase.bowling.bowler_credited_wickets}`
                        : '—'
                    }}
                  </td>
                  <td>{{ phase.bowling?.legal_balls ?? '—' }}</td>
                  <td>{{ phase.bowling?.bowling_economy ?? '—' }}</td>
                  <td>{{ phase.bowling?.legal_dot_percentage ?? '—' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </template>
    </section>

    <section
      v-if="canManageTeams && (teamsOrganizationId === organizationId || (retainedReportDisplayed && canDisplayRetainedReport(organizationId, selectedTeamId)))"
      class="coverage"
      aria-labelledby="coach-report-heading"
    >
      <h3 id="coach-report-heading">Team coach report</h3>
      <p v-if="retainedReportDisplayed">
        Saved five-match report for this Team. Based on recorded delivery data.
        Historical completeness has not been verified.
      </p>
      <p v-else>
        Private five-match review for the selected Team and as-of date. Based on recorded delivery
        data. Historical completeness has not been verified.
      </p>
      <button
        v-if="teamsOrganizationId === organizationId"
        type="button"
        :disabled="!selectedTeamId || !asOfDate || reportState === 'loading'"
        @click="
          reportRequested = true;
          reportRequestCount += 1;
        "
      >
        View report
      </button>
      <p v-if="reportState === 'idle'" role="status">
        Choose an as-of date above to view the report.
      </p>
      <p v-else-if="reportState === 'loading'" role="status">Loading Team coach report…</p>
      <p v-else-if="reportState === 'unavailable_access'" role="alert">
        Team coach report is unavailable for your current access.
      </p>
      <p v-else-if="reportState === 'scope_too_large'" role="alert">
        Report scope exceeds the safe workload limit.
      </p>
      <p v-else-if="reportState === 'request_failure'" role="alert">{{ reportError }}</p>
      <p v-else-if="reportState === 'not_ready'" role="status">
        Insufficient history: {{ coachReport?.readiness.remaining_match_count }} more usable prior
        matches needed.
      </p>
      <p v-else-if="reportState === 'data_unavailable'" role="status">
        Report evidence is unavailable or changed during calculation.
      </p>
      <template
        v-if="reportState === 'ready' && coachReport && coachReport.batting && coachReport.bowling"
      >
        <p>
          Five verified original 25-over matches before {{ coachReport.readiness.as_of_date }}.
          Sample size: {{ coachReport.sample_size }}. Recorded rows:
          {{ coachReport.recorded_delivery_rows }}.
        </p>
        <div class="cards">
          <section class="metric-card" aria-labelledby="report-batting-heading">
            <h4 id="report-batting-heading">Batting aggregate</h4>
            <p>
              Team runs: {{ coachReport.batting.team_runs }}; wickets lost:
              {{ coachReport.batting.wickets_lost }}; legal balls:
              {{ coachReport.batting.legal_balls }}; runs per six legal balls:
              {{ coachReport.batting.run_rate ?? '—' }}.
            </p>
          </section>
          <section class="metric-card" aria-labelledby="report-bowling-heading">
            <h4 id="report-bowling-heading">Bowling aggregate</h4>
            <p>
              Opposition runs: {{ coachReport.bowling.opposition_team_runs }}; team wickets:
              {{ coachReport.bowling.team_wickets }}; legal balls:
              {{ coachReport.bowling.legal_balls }}; runs conceded per six legal balls:
              {{ coachReport.bowling.team_concession_rate ?? '—' }}.
            </p>
          </section>
        </div>
        <h4 id="report-trend-heading">Recent-match trend</h4>
        <div class="trend-scroll">
          <table aria-labelledby="report-trend-heading">
            <thead>
              <tr>
                <th>Match (oldest first)</th>
                <th>Played date</th>
                <th>Batting runs</th>
                <th>Batting legal balls</th>
                <th>Run rate</th>
                <th>Opposition runs</th>
                <th>Bowling legal balls</th>
                <th>Concession rate</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="match in coachReport.matches" :key="match.ordinal">
                <th>{{ match.ordinal }}</th>
                <td>{{ match.played_date }}</td>
                <td>{{ match.batting.team_runs }}</td>
                <td>{{ match.batting.legal_balls }}</td>
                <td>{{ match.batting.run_rate ?? '—' }}</td>
                <td>{{ match.bowling.opposition_team_runs }}</td>
                <td>{{ match.bowling.legal_balls }}</td>
                <td>{{ match.bowling.team_concession_rate ?? '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <h4 id="report-phases-heading">Phase observations and coverage</h4>
        <p>
          Analytical bands: opening 1–5, middle 6–20, closing 21–25. These are not official
          powerplay rules. Unplayed overs are not inferred. Matches without usable phase positions:
          {{ coachReport.phase_unavailable_matches }}.
        </p>
        <div class="trend-scroll">
          <table aria-labelledby="report-phases-heading">
            <thead>
              <tr>
                <th>Band</th>
                <th>Batting observed / unavailable matches</th>
                <th>Batting rows</th>
                <th>Batting runs / legal balls</th>
                <th>Bowling observed / unavailable matches</th>
                <th>Bowling rows</th>
                <th>Opposition runs / legal balls</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="phase in coachReport.phases" :key="phase.name">
                <th>{{ phase.name }} ({{ phase.start_over }}–{{ phase.end_over }})</th>
                <td>
                  {{ phase.batting_observed_matches }} / {{ phase.batting_unavailable_matches }}
                </td>
                <td>{{ phase.batting_recorded_rows }}</td>
                <td>
                  {{
                    phase.batting
                      ? `${phase.batting.team_runs} / ${phase.batting.legal_balls}`
                      : 'Unavailable'
                  }}
                </td>
                <td>
                  {{ phase.bowling_observed_matches }} / {{ phase.bowling_unavailable_matches }}
                </td>
                <td>{{ phase.bowling_recorded_rows }}</td>
                <td>
                  {{
                    phase.bowling
                      ? `${phase.bowling.opposition_team_runs} / ${phase.bowling.legal_balls}`
                      : 'Unavailable'
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="coachReport.phase_unavailable_matches" role="status">
          Phase positions are unavailable for some matches; the independently valid form above
          remains available.
        </p>
        <ul v-if="coachReport.observations.length" aria-label="Factual phase comparisons">
          <li
            v-for="observation in coachReport.observations"
            :key="`${observation.subject}-${observation.earlier_band}-${observation.later_band}`"
          >
            {{ observation.subject }}: {{ observation.earlier_band }}
            {{ observation.earlier_runs }} runs / {{ observation.earlier_legal_balls }} legal balls
            ({{ observation.earlier_rate }} per six) and {{ observation.later_band }}
            {{ observation.later_runs }} runs / {{ observation.later_legal_balls }} legal balls ({{
              observation.later_rate
            }}
            per six), across {{ observation.observed_matches }} observed matches. Evidence: phase
            table above.
          </li>
        </ul>
        <p v-else>No directly comparable phase rates are available for review.</p>
      </template>
    </section>

    <RouterLink
      v-if="canManageTeams"
      class="back-link"
      :to="`${organizationBasePath}/${organizationId}/statistics`"
    >
      Back to Free statistics
    </RouterLink>
  </section>
</template>

<style scoped>
.panel {
  padding: 1.4rem;
  border: 1px solid #3b4768;
  border-top: 0;
  background: #171e30;
}
.eyebrow {
  color: #70d7b0;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.08em;
}
.notice,
.boundary-note,
.coverage,
.metric-card {
  margin: 0.8rem 0;
  padding: 0.8rem;
  border: 1px solid #53617c;
  border-radius: 8px;
}
.error {
  border-color: #d56b6b;
}
.boundary-note {
  border-left: 4px solid #f2bb5f;
  background: #292536;
}
.scope-controls,
.cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
  gap: 1rem;
}
label {
  display: grid;
  gap: 0.4rem;
  font-weight: 700;
}
select,
input {
  min-height: 2.5rem;
  padding: 0.4rem;
}
dl {
  display: grid;
  grid-template-columns: minmax(12rem, 1fr) auto;
  gap: 0.45rem 1rem;
}
dd {
  margin: 0;
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.warnings {
  padding-left: 1.25rem;
}
.back-link {
  display: inline-block;
  margin-top: 1rem;
}
.trend-scroll {
  overflow-x: auto;
}
table {
  border-collapse: collapse;
  min-width: 70rem;
}
th,
td {
  padding: 0.5rem;
  border: 1px solid #53617c;
  text-align: right;
}
</style>
