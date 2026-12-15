import {
  BarChart3,
  CheckCircle2,
  Clapperboard,
  FileText,
  Image,
  LayoutDashboard,
  Library,
  Mic,
  Music,
  Search,
  Send,
  Settings,
  ShieldCheck,
  Sparkles,
  Tags,
  type LucideIcon,
} from "lucide-react";

export type NavItem = {
  path: string;
  label: string;
  icon: LucideIcon;
  description: string;
  /** Name of the same page in the classic Streamlit studio (used until this page is rebuilt). */
  classic?: string;
  /** Phase in which the React version lands; undefined means it is built. */
  phase?: string;
  /** Left out of the sidebar (the page still works and can be found with search). */
  hidden?: boolean;
};

export type NavGroup = { label: string; items: NavItem[] };

export const NAV: NavGroup[] = [
  {
    label: "Studio",
    items: [
      { path: "/make", label: "Make a video", icon: Sparkles, description: "Type a topic; the studio makes the video, you press Publish." },
      { path: "/", label: "Overview", icon: LayoutDashboard, description: "Where every video is and what needs you." },
      { path: "/library", label: "Content Library", icon: Library, description: "Every video, its stage and its files." },
      { path: "/media", label: "Media Library", icon: Music, description: "Licensed music, pictures and clips reused in videos." },
    ],
  },
  {
    label: "Create",
    items: [
      { path: "/research", label: "Topic Research", icon: Search, description: "Find and score topics.", classic: "Topic Research" },
      { path: "/approvals", label: "Approval Center", icon: CheckCircle2, description: "Gate 1 Topic and Gate 2 Final Video.", classic: "Approval Center", hidden: true },
      { path: "/script", label: "Script Studio", icon: FileText, description: "Write and refine scripts.", classic: "Script Studio" },
      { path: "/voice", label: "Voice Studio", icon: Mic, description: "Voiceovers and subtitles.", classic: "Voice Studio" },
      { path: "/production", label: "Video Production", icon: Clapperboard, description: "Scenes, rendering and previews.", classic: "Video Production" },
      { path: "/thumbnails", label: "Thumbnail Studio", icon: Image, description: "Thumbnail variations.", classic: "Thumbnail Studio" },
      { path: "/seo", label: "SEO Studio", icon: Tags, description: "Titles, descriptions and hashtags.", classic: "SEO Studio" },
      { path: "/quality", label: "Quality Audit", icon: ShieldCheck, description: "Checks before final approval.", classic: "Quality Audit" },
    ],
  },
  {
    label: "Grow",
    items: [
      { path: "/publishing", label: "Publishing Center", icon: Send, description: "Upload, schedule and history.", classic: "Publishing Center" },
      { path: "/analytics", label: "Analytics", icon: BarChart3, description: "Real channel performance.", classic: "YouTube Analytics" },
      { path: "/settings", label: "Settings", icon: Settings, description: "Providers, voices and defaults.", classic: "Settings" },
    ],
  },
];

export const NAV_ITEMS: NavItem[] = NAV.flatMap((g) => g.items);

export function findNav(pathname: string): NavItem | undefined {
  if (pathname === "/") return NAV_ITEMS.find((i) => i.path === "/");
  return NAV_ITEMS.find((i) => i.path !== "/" && pathname.startsWith(i.path));
}
