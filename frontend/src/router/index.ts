import { createRouter, createWebHistory, createWebHashHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import { getStoredToken } from '@/services/api'
import { useAuthStore } from '@/stores/authStore'
import { authEntryRedirect } from '@/utils/safeRedirect'

// Choose routing strategy at build/deploy time
// - history (default): clean URLs like /game/123/scoring (needs server fallback to index.html)
// - hash: URLs like /#/game/123/scoring (works on any static host)
const ROUTER_MODE = (import.meta as any).env?.VITE_ROUTER_MODE || 'history'
const history = ROUTER_MODE === 'hash'
  ? createWebHashHistory(import.meta.env.BASE_URL)
  : createWebHistory(import.meta.env.BASE_URL)

const organizationAdminChildren = (namePrefix: 'school' | 'club'): RouteRecordRaw[] => [
  {
    path: '',
    name: `${namePrefix}-overview`,
    component: () => import('@/views/school/SchoolOverviewView.vue'),
  },
  {
    path: 'teams',
    name: `${namePrefix}-teams`,
    component: () => import('@/views/school/SchoolTeamsView.vue'),
  },
  {
    path: 'teams/:teamId',
    name: `${namePrefix}-team-roster`,
    component: () => import('@/views/school/SchoolTeamRosterView.vue'),
  },
  {
    path: 'players',
    name: `${namePrefix}-players`,
    component: () => import('@/views/school/SchoolPlayersView.vue'),
  },
  {
    path: 'imports',
    name: `${namePrefix}-import`,
    component: () => import('@/views/school/SchoolImportView.vue'),
  },
  {
    path: 'matches/new',
    name: `${namePrefix}-match-setup`,
    component: () => import('@/views/school/SchoolMatchSetupView.vue'),
  },
  {
    path: 'practice',
    name: `${namePrefix}-practice`,
    component: () => import('@/views/school/PracticeMatchView.vue'),
  },
  {
    path: 'statistics',
    name: `${namePrefix}-statistics`,
    component: () => import('@/views/school/SchoolStatisticsView.vue'),
  },
  {
    path: 'team-performance',
    name: `${namePrefix}-team-performance`,
    component: () => import('@/views/school/OrganizationTeamPerformanceView.vue'),
  },
  {
    path: 'fixtures-results',
    name: `${namePrefix}-fixtures-results`,
    component: () => import('@/views/school/SchoolFixturesResultsView.vue'),
  },
  {
    path: 'selection/:fixtureId/:teamId',
    name: `${namePrefix}-selection-plan`,
    component: () => import('@/views/school/OrganizationSelectionPlanView.vue'),
  },
  {
    path: 'competitions',
    name: `${namePrefix}-competitions`,
    component: () => import('@/views/school/SchoolCompetitionsView.vue'),
  },
  {
    path: 'community',
    name: `${namePrefix}-community-settings`,
    component: () => import('@/views/school/OrganizationCommunitySettingsView.vue'),
  },
  {
    path: 'events',
    name: `${namePrefix}-events`,
    component: () => import('@/views/school/OrganizationEventsView.vue'),
  },
  {
    path: 'announcements',
    name: `${namePrefix}-announcements`,
    component: () => import('@/views/school/OrganizationAnnouncementsView.vue'),
  },
  {
    path: 'notifications',
    name: `${namePrefix}-notifications`,
    component: () => import('@/views/school/OrganizationNotificationsView.vue'),
  },
  {
    path: 'availability/:targetType/:targetId',
    name: `${namePrefix}-availability`,
    component: () => import('@/views/school/OrganizationAvailabilityView.vue'),
  },
  {
    path: 'attendance/:eventId',
    name: `${namePrefix}-attendance`,
    component: () => import('@/views/school/OrganizationAttendanceView.vue'),
  },
]

const router = createRouter({
  history,
  routes: [
    {
      path: '/',
      redirect: '/landing',
    },
    {
      path: '/landing',
      name: 'landing',
      component: () => import('@/views/LandingView.vue'),
    },
    {
      path: '/pricing',
      name: 'pricing',
      component: () => import('@/views/PricingView.vue'),
    },
    {
      path: '/setup',
      name: 'setup',
      component: () => import('@/views/MatchSetupView.vue'),
    },
    {
      path: '/analytics',
      name: 'AnalyticsView',
      component: () => import('@/views/AnalyticsView.vue'),
    },
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/LoginView.vue'),
    },
    { path: '/register', name: 'register', component: () => import('@/views/RegisterView.vue') },
    {
      path: '/schools/free',
      name: 'school-free',
      component: () => import('@/views/school/SchoolFreeView.vue'),
      meta: { organizationType: 'school' },
    },
    {
      path: '/clubs/free',
      name: 'club-free',
      component: () => import('@/views/school/SchoolFreeView.vue'),
      meta: { organizationType: 'club' },
    },
    {
      path: '/player/:playerId',
      name: 'PlayerProfile',
      component: () => import('@/views/PlayerProfileView.vue'),
      props: true,
    },
    {
      // Legacy route - kept for backwards compatibility
      path: '/players/:playerId/profile',
      name: 'player-profile',
      component: () => import('@/views/PlayerProfileView.vue'),
      props: true,
    },
    {
      path: '/leaderboard',
      name: 'leaderboard',
      component: () => import('@/views/LeaderboardView.vue'),
    },
    {
      path: '/fan',
      name: 'fan-mode',
      component: () => import('@/views/FanModeView.vue'),
    },
    {
      path: '/e2e',
      name: 'e2e-view',
      component: () => import('@/views/E2EView.vue'),
    },
    {
      path: '/design-system',
      name: 'DesignSystemShowcase',
      component: () => import('@/views/DesignSystemShowcaseView.vue'),
      meta: { requiresAuth: false, internal: true, title: 'Design System' },
    },
    {
      path: '/coaches',
      name: 'CoachesDashboard',
      component: () => import('@/views/CoachesDashboardView.vue'),
      meta: { requiresAuth: true, title: 'Coaches Dashboard' },
    },
    {
      path: '/coaches/video-sessions',
      name: 'CoachProPlusVideoSessions',
      component: () => import('@/views/CoachProPlusVideoSessionsView.vue'),
      meta: { requiresAuth: true, title: 'Video Sessions — Cricksy' },
    },
    {
      path: '/analyst',
      name: 'AnalystWorkspace',
      component: () => import('@/views/AnalystWorkspaceView.vue'),
      meta: { requiresAuth: true, title: 'Analyst Workspace — Cricksy' },
    },
    {
      path: '/analyst/match/:matchId',
      name: 'MatchCaseStudy',
      component: () => import('@/views/MatchCaseStudyView.vue'),
      meta: { requiresAuth: true, title: 'Match Case Study — Cricksy' },
    },
    {
      path: '/game/:gameId/select-xi',
      name: 'team-select',
      component: () => import('@/views/TeamSelectionView.vue'),
    },
    {
      path: '/game/:gameId/scoring',
      name: 'GameScoringView',
      component: () => import('@/views/GameScoringView.vue'),
      props: true,
    },

    // --- Viewer routes ---
    {
      path: '/view/:gameId',
      name: 'viewer-scoreboard',
      component: () => import('@/views/ViewerScoreboardView.vue'),
      props: route => ({ gameId: String(route.params.gameId) }),
    },
    {
      path: '/embed/:gameId',
      name: 'embed-scoreboard',
      component: () => import('@/views/EmbedScoreboardView.vue'),
      // pass query params (theme/title/logo...) through as props too
      props: route => ({ gameId: String(route.params.gameId), ...route.query }),
    },
    {
      path: '/school-scorecards/:gameId',
      name: 'school-public-scorecard',
      component: () => import('@/views/school/SchoolPublicScorecardView.vue'),
      props: true,
    },
    { path: '/practice-scorecards/:gameId', name: 'public-practice-scorecard', component: () => import('@/views/school/SchoolPublicScorecardView.vue'), props: route => ({ gameId: String(route.params.gameId), practice: true }) },
    { path: '/community/:publicIdentifier/competitions/:competitionPublicKey', name: 'public-competition', component: () => import('@/views/PublicCompetitionView.vue'), props: true },
    { path: '/community/:publicIdentifier/competitions/:competitionPublicKey/fixtures/:fixturePublicIdentifier', name: 'public-fixture', component: () => import('@/views/PublicFixtureView.vue'), props: true },
    { path: '/community/:publicIdentifier/competitions/:competitionPublicKey/results/:fixturePublicIdentifier', name: 'public-result', component: () => import('@/views/PublicFixtureView.vue'), props: route => ({ ...route.params, resultOnly: true }) },
    { path: '/community/:publicIdentifier/competitions/:competitionPublicKey/scorecards/:scorecardPublicIdentifier', name: 'public-competition-scorecard', component: () => import('@/views/school/SchoolPublicScorecardView.vue'), props: true },
    {
      path: '/community/:publicIdentifier/competitions/:competitionPublicKey/scorecards/:scorecardPublicIdentifier/overlay',
      name: 'public-competition-scorecard-overlay',
      component: () => import('@/views/school/SchoolPublicScorecardView.vue'),
      props: route => ({
        publicIdentifier: String(route.params.publicIdentifier ?? ''),
        competitionPublicKey: String(route.params.competitionPublicKey ?? ''),
        scorecardPublicIdentifier: String(route.params.scorecardPublicIdentifier ?? ''),
        overlay: true,
      }),
      meta: { layout: 'obs-overlay' },
    },
    {
      path: '/community/:publicIdentifier',
      name: 'organization-community',
      component: () => import('@/views/OrganizationCommunityView.vue'),
      props: true,
    },
    {
      path: '/community/:publicIdentifier/teams/:teamPublicIdentifier',
      name: 'public-team',
      component: () => import('@/views/PublicTeamView.vue'),
      props: true,
    },
    {
      path: '/saved-public-pages',
      name: 'saved-public-pages',
      component: () => import('@/views/SavedPublicPagesView.vue'),
    },

    // --- Help route ---
    {
      path: '/help',
      name: 'help',
      component: () => import('@/views/HelpView.vue'),
      meta: { title: 'Help — Cricksy Scorer' },
    },

    // --- Tournament routes ---
    {
      path: '/tournaments',
      name: 'tournaments',
      component: () => import('@/views/TournamentDashboardView.vue'),
    },
    {
      path: '/tournaments/:tournamentId',
      name: 'tournament-detail',
      component: () => import('@/views/TournamentDetailView.vue'),
    },

    // --- Team Management routes ---
    {
      path: '/teams',
      name: 'team-management',
      component: () => import('@/views/TeamManagementView.vue'),
      meta: { requiresAuth: true, title: 'Team Management — Cricksy' },
    },

    // --- Organization Management route ---
    {
      path: '/org-management',
      name: 'org-management',
      component: () => import('@/views/OrgManagementView.vue'),
      meta: { requiresAuth: true, title: 'Organization Management — Cricksy' },
    },

    // --- AI Usage Dashboard route ---
    {
      path: '/usage',
      name: 'usage-dashboard',
      component: () => import('@/views/UsageDashboardView.vue'),
      meta: { requiresAuth: true, title: 'AI Usage Dashboard — Cricksy' },
    },

    // --- Settings route ---
    {
      path: '/settings',
      name: 'settings',
      component: () => import('@/views/SettingsView.vue'),
      meta: { requiresAuth: true, title: 'Settings — Cricksy' },
    },

    // --- Profile route ---
    {
      path: '/profile',
      name: 'profile',
      component: () => import('@/views/ProfileView.vue'),
      meta: { requiresAuth: true, title: 'Profile — Cricksy' },
    },

    // --- Route-scoped free organization administration (shared School/Club implementation) ---
    {
      path: '/schools',
      name: 'school-directory',
      component: () => import('@/views/school/SchoolDirectoryView.vue'),
      meta: { requiresAuth: true, title: 'Your Schools — Cricksy', organizationType: 'school' },
    },
    {
      path: '/schools/create',
      name: 'school-create',
      component: () => import('@/views/school/SchoolCreateView.vue'),
      meta: { requiresAuth: true, title: 'Create School — Cricksy', organizationType: 'school' },
    },
    {
      path: '/schools/:organizationId',
      component: () => import('@/views/school/SchoolAdminShellView.vue'),
      meta: {
        requiresAuth: true,
        title: 'School Administration — Cricksy',
        organizationType: 'school',
      },
      children: organizationAdminChildren('school'),
    },
    {
      path: '/clubs',
      name: 'club-directory',
      component: () => import('@/views/school/SchoolDirectoryView.vue'),
      meta: { requiresAuth: true, title: 'Your Clubs — Cricksy', organizationType: 'club' },
    },
    {
      path: '/clubs/create',
      name: 'club-create',
      component: () => import('@/views/school/SchoolCreateView.vue'),
      meta: { requiresAuth: true, title: 'Create Club — Cricksy', organizationType: 'club' },
    },
    {
      path: '/clubs/:organizationId',
      component: () => import('@/views/school/SchoolAdminShellView.vue'),
      meta: {
        requiresAuth: true,
        title: 'Club Administration — Cricksy',
        organizationType: 'club',
      },
      children: organizationAdminChildren('club'),
    },

    // --- Admin routes ---
    {
      path: '/admin/operational-incidents',
      name: 'AdminOperationalIncidents',
      component: () => import('@/views/AdminOperationalIncidentsView.vue'),
      meta: { requiresAuth: true, requiresAdmin: true, title: 'Operational Incidents — Cricksy' },
    },
    {
      path: '/admin/beta-users',
      name: 'AdminUserManagement',
      component: () => import('@/views/AdminUserManagementView.vue'),
      meta: { requiresAuth: true, requiresAdmin: true, title: 'Beta User Management — Cricksy' },
    },
    {
      path: '/admin/sponsor-placements',
      name: 'platform-sponsor-placements',
      component: () => import('@/views/PlatformSponsorPlacementsView.vue'),
      meta: { requiresAuth: true, requiresAdmin: true, title: 'Sponsor Placements - Cricksy' },
    },

    // --- Coach routes ---
    {
      path: '/coach/dashboard',
      name: 'coach-dashboard',
      component: () => import('@/views/CoachesDashboardView.vue'),
      meta: { requiresCoach: true },
    },

    // --- Analyst routes ---
    {
      path: '/analyst/workspace',
      name: 'analyst-workspace',
      component: () => import('@/views/AnalystWorkspaceView.vue'),
      meta: { requiresAnalyst: true },
    },

    // Catch-all → setup
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
  scrollBehavior() {
    return { top: 0 }
  },
})

// ---------------------------------------------------------------------------
// Legacy hash-link fallback when running in HISTORY mode + RBAC protections
// ---------------------------------------------------------------------------
router.beforeEach(async (to, _from, next) => {
  if (ROUTER_MODE !== 'hash') {
    // Only intervene on the very first navigation to "/" when a hash is present
    if ((to.fullPath === '/' || to.name === 'setup') && typeof window !== 'undefined') {
      const raw = window.location.hash || '' // e.g. "#/embed/abc?theme=dark"
      if (raw.startsWith('#/')) {
        const hashPath = raw.slice(1) // "/embed/abc?theme=dark"
        // Extract path and query from the hash
        const [pathOnly, queryString = ''] = hashPath.split('?')
        const params = Object.fromEntries(new URLSearchParams(queryString))

        // Match legacy patterns and redirect
        const embedMatch = pathOnly.match(/^\/embed\/([^/?#]+)/)
        const viewMatch = pathOnly.match(/^\/view\/([^/?#]+)/)
        if (embedMatch) {
          return next({ name: 'embed-scoreboard', params: { gameId: embedMatch[1] }, query: params })
        }
        if (viewMatch) {
          return next({ name: 'viewer-scoreboard', params: { gameId: viewMatch[1] }, query: params })
        }
      }
    }
  }

  const auth = useAuthStore()

  if (!auth.token) {
    const storedToken = getStoredToken()
    if (storedToken) {
      auth.$patch({ token: storedToken })
    }
  }

  if (
    !auth.user
    && auth.token
    && to.name !== 'public-competition-scorecard'
    && to.name !== 'public-competition-scorecard-overlay'
  ) {
    await auth.loadUser()
  }

  // --- General auth guard -------------------------------------------------
  // Public: /login, /landing, /pricing and viewer/embed routes
  const publicPaths = ['/login', '/register', '/landing', '/pricing', '/schools/free', '/clubs/free']
  const publicNames = [
    'landing',
    'pricing',
    'viewer-scoreboard',
    'embed-scoreboard',
    'school-public-scorecard', 'organization-community', 'public-team', 'public-competition', 'public-fixture', 'public-result', 'public-competition-scorecard', 'public-competition-scorecard-overlay', 'register', 'school-free', 'club-free',
  ]

  const isPublic = publicPaths.includes(to.path) || (to.name != null && publicNames.includes(String(to.name)))

  // If not public and not logged in -> redirect to login with return path
  if (!isPublic && !auth.isLoggedIn) {
    return next({ path: '/login', query: { redirect: to.fullPath } })
  }

  // If logged in and trying to reach login, send to setup
  if ((to.path === '/login' || to.path === '/register') && auth.isLoggedIn) {
    return next(authEntryRedirect(to.query.redirect))
  }

  const orgProtected = ['/tournaments', '/analytics']
  const isOrgProtected = orgProtected.some(prefix => to.path.startsWith(prefix))

  if (isOrgProtected) {
    if (!auth.isLoggedIn) {
      return next({ path: '/login', query: { redirect: to.fullPath } })
    }
    if (!auth.isOrg && !auth.isSuper) {
      return next('/')
    }
  }

  // Coach-protected routes
  if (to.meta.requiresCoach) {
    if (!auth.isLoggedIn) {
      return next({ path: '/login', query: { redirect: to.fullPath } })
    }
    if (!auth.isCoach && !auth.isOrg && !auth.isSuper) {
      return next('/')
    }
  }

  // Analyst-protected routes
  if (to.meta.requiresAnalyst) {
    if (!auth.isLoggedIn) {
      return next({ path: '/login', query: { redirect: to.fullPath } })
    }
    if (!auth.isAnalyst && !auth.isOrg && !auth.isSuper) {
      return next('/')
    }
  }

  // Admin-protected routes (super admin only)
  if (to.meta.requiresAdmin) {
    if (!auth.isLoggedIn) {
      return next({ path: '/login', query: { redirect: to.fullPath } })
    }
    if (!auth.isSuper) {
      return next('/')
    }
  }

  return next()
})

export default router
