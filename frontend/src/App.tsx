import { lazy, Suspense } from "react";
import { createBrowserRouter, RouterProvider } from "react-router";
import { NAV_ITEMS } from "@/lib/nav";
import { AppShell } from "@/components/shell/AppShell";
import { Skeleton } from "@/components/ui/Skeleton";
const OverviewPage = lazy(() => import("@/pages/Overview"));

const LibraryPage = lazy(() => import("@/pages/Library"));
const ResearchPage = lazy(() => import("@/pages/Research"));
const ApprovalsPage = lazy(() => import("@/pages/Approvals"));
const ScriptPage = lazy(() => import("@/pages/Script"));
const VoicePage = lazy(() => import("@/pages/Voice"));
const ProductionPage = lazy(() => import("@/pages/Production"));
const ThumbnailsPage = lazy(() => import("@/pages/Thumbnails"));
const SeoPage = lazy(() => import("@/pages/Seo"));
const QualityPage = lazy(() => import("@/pages/Quality"));
const PublishingPage = lazy(() => import("@/pages/Publishing"));
const AnalyticsPage = lazy(() => import("@/pages/Analytics"));
const SettingsPage = lazy(() => import("@/pages/Settings"));
const MediaLibraryPage = lazy(() => import("@/pages/MediaLibrary"));
const AutopilotPage = lazy(() => import("@/pages/Autopilot"));
const ClassicPage = lazy(() => import("@/pages/ClassicPage"));
const NotFound = lazy(() => import("@/pages/NotFound"));

function PageFallback() {
  return (
    <div className="space-y-4">
      <Skeleton className="h-10 w-64" />
      <Skeleton className="h-40" />
      <Skeleton className="h-64" />
    </div>
  );
}

const wrap = (el: React.ReactNode) => <Suspense fallback={<PageFallback />}>{el}</Suspense>;

const router = createBrowserRouter([
  {
    path: "/",
    element: <AppShell />,
    children: [
      { index: true, element: wrap(<OverviewPage />) },
      { path: "library", element: wrap(<LibraryPage />) },
      { path: "research", element: wrap(<ResearchPage />) },
      { path: "approvals", element: wrap(<ApprovalsPage />) },
      { path: "script", element: wrap(<ScriptPage />) },
      { path: "voice", element: wrap(<VoicePage />) },
      { path: "production", element: wrap(<ProductionPage />) },
      { path: "thumbnails", element: wrap(<ThumbnailsPage />) },
      { path: "seo", element: wrap(<SeoPage />) },
      { path: "quality", element: wrap(<QualityPage />) },
      { path: "publishing", element: wrap(<PublishingPage />) },
      { path: "analytics", element: wrap(<AnalyticsPage />) },
      { path: "settings", element: wrap(<SettingsPage />) },
      { path: "media", element: wrap(<MediaLibraryPage />) },
      { path: "make", element: wrap(<AutopilotPage />) },
      // Pages not rebuilt yet point to the working page in the classic studio.
      ...NAV_ITEMS.filter((i) => i.phase).map((i) => ({ path: i.path.slice(1), element: wrap(<ClassicPage />) })),
      { path: "*", element: wrap(<NotFound />) },
    ],
  },
]);

export default function App() {
  return <RouterProvider router={router} />;
}
