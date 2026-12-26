# Task improvement history

New improvement tasks start in ordinary chat through A2A. Retired standalone launchers have no runtime entry point.

| Surface | Owner |
| --- | --- |
| Legacy redirects and deep links | `../../app/router.tsx` |
| Read-only runs, worktrees, proposals and evidence | `../EvolutionRoute.tsx` |
| Dataset filters | `../EvolutionDatasetCatalogPanel.tsx` |
| Reviews and retained controls | `../SupervisedReviewRoute.tsx` and `../SupervisedWorkspaceControls.tsx` |
| Member chat links and presentation | `evolutionRouteModel.ts` |
| Shared cache updates | `../evolutionWorkspaceCache.ts` |

Keep the history route read-only. See `../EvolutionRoute.layout.test.ts` for the navigation and transport contracts.
