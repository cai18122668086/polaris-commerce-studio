import { forwardRef } from "react";
import type { LucideIcon, LucideProps } from "lucide-react";
import { withBasePath } from "@/lib/base-path";

/**
 * 面性图标层（2026-12-04 墨夜极光内页重做）：和 lucide-react 同名、同参数，画的是 public/aurora/icons.svg
 * 里的 Remix fill 图标。内页把常用的线性图标从这里引入，国内用户习惯的「面性、饱满」就统一了；
 * 加载圈（LoaderCircle）和这里没有对应形状的图标仍从 lucide-react 引入。
 * 名字对照见 FILLED_ICON_MAP，转换脚本 scripts/aurora-icons.py。
 */
function make(id: string, displayName: string): LucideIcon {
  const Icon = forwardRef<SVGSVGElement, LucideProps>(function FilledIcon(props, ref) {
    const { size = 24, className, style, color, strokeWidth, absoluteStrokeWidth, children, ...rest } = props;
    void strokeWidth; void absoluteStrokeWidth; void children;
    const labelled = Boolean(rest["aria-label"] || rest["aria-labelledby"]);
    return (
      <svg ref={ref} {...rest} width={size} height={size} focusable="false"
        aria-hidden={labelled ? undefined : (rest["aria-hidden"] ?? true)}
        className={["aurora-fill-icon", className].filter(Boolean).join(" ")}
        style={{ fill: color ?? "currentColor", flex: "none", ...style }}>
        <use href={`${withBasePath("/aurora/icons.svg")}#i-${id}`} />
      </svg>
    );
  });
  Icon.displayName = displayName;
  return Icon as unknown as LucideIcon;
}

export const FILLED_ICON_MAP = {
  Check: "check", CheckCircle2: "check", CircleCheck: "check", CircleCheckBig: "check",
  X: "close", ArrowRight: "right", ChevronRight: "right", ArrowLeft: "arrowl", ChevronLeft: "arrowl",
  Sparkles: "magic", Wand2: "magic", WandSparkles: "magic", Plus: "add",
  RefreshCw: "redo", RefreshCcw: "redo", RotateCcw: "redo", RotateCw: "redo", Undo2: "undo",
  Search: "search", Play: "play", ImagePlus: "image", Image: "image", ImageIcon: "image", Images: "image",
  Upload: "upload", Copy: "copy", Download: "download", ArrowDownToLine: "download",
  Clock3: "time", Clock: "time", History: "time", FileText: "file", BookOpenText: "book", Library: "book", BookOpen: "book",
  AlertCircle: "alert", CircleAlert: "alert", AlertTriangle: "alert", TriangleAlert: "alert", FileWarning: "alert",
  Flame: "fire", Film: "film", Video: "video", FileVideo: "video", Clapperboard: "clapper",
  PencilLine: "edit", Pencil: "edit", FilePenLine: "edit", SquarePen: "edit", Grid2X2: "grid", LayoutGrid: "grid",
  LayoutDashboard: "grid", Settings2: "filter", Settings: "filter",
  ArrowUpRight: "right", CloudUpload: "upload", List: "list", TimerReset: "time",
  CircleHelp: "help", HelpCircle: "help", Gift: "gift", SlidersHorizontal: "filter", Filter: "filter",
  ShoppingBag: "bag", Mic: "mic", Layers3: "layers", Layers: "layers", Info: "info", Globe2: "global", Globe: "global",
  FolderOpen: "folder", Folder: "folder", Eye: "eye", Coins: "coin", Wallet: "wallet", Star: "star", ScanLine: "scan",
  Paintbrush2: "brush", Paintbrush: "brush", Brush: "brush", Palette: "brush", Eraser: "eraser", Trash2: "delete", Trash: "delete",
  UserRound: "user", User: "user", UsersRound: "team", Users: "team", Crown: "vip", Bell: "bell", BellRing: "bell", Megaphone: "bell",
  Lock: "lock", Share2: "share", Heart: "heart", Mail: "mail", Menu: "menu", Shirt: "shirt", Store: "store",
  Calendar: "calendar", CalendarDays: "calendar", ZoomIn: "zoom", MoreHorizontal: "more", Ellipsis: "more", QrCode: "qr",
} as const;

export const Check = make("check", "Check");
export const CheckCircle2 = make("check", "CheckCircle2");
export const CircleCheck = make("check", "CircleCheck");
export const CircleCheckBig = make("check", "CircleCheckBig");
export const X = make("close", "X");
export const ArrowRight = make("right", "ArrowRight");
export const ChevronRight = make("right", "ChevronRight");
export const ArrowLeft = make("arrowl", "ArrowLeft");
export const ChevronLeft = make("arrowl", "ChevronLeft");
export const Sparkles = make("magic", "Sparkles");
export const Wand2 = make("magic", "Wand2");
export const WandSparkles = make("magic", "WandSparkles");
export const Plus = make("add", "Plus");
export const RefreshCw = make("redo", "RefreshCw");
export const RefreshCcw = make("redo", "RefreshCcw");
export const RotateCcw = make("redo", "RotateCcw");
export const RotateCw = make("redo", "RotateCw");
export const Undo2 = make("undo", "Undo2");
export const Search = make("search", "Search");
export const Play = make("play", "Play");
export const ImagePlus = make("image", "ImagePlus");
export const Image = make("image", "Image");
export const ImageIcon = make("image", "ImageIcon");
export const Images = make("image", "Images");
export const Upload = make("upload", "Upload");
export const Copy = make("copy", "Copy");
export const Download = make("download", "Download");
export const ArrowDownToLine = make("download", "ArrowDownToLine");
export const Clock3 = make("time", "Clock3");
export const Clock = make("time", "Clock");
export const History = make("time", "History");
export const FileText = make("file", "FileText");
export const BookOpenText = make("book", "BookOpenText");
export const Library = make("book", "Library");
export const BookOpen = make("book", "BookOpen");
export const AlertCircle = make("alert", "AlertCircle");
export const CircleAlert = make("alert", "CircleAlert");
export const AlertTriangle = make("alert", "AlertTriangle");
export const TriangleAlert = make("alert", "TriangleAlert");
export const FileWarning = make("alert", "FileWarning");
export const Flame = make("fire", "Flame");
export const Film = make("film", "Film");
export const Video = make("video", "Video");
export const FileVideo = make("video", "FileVideo");
export const Clapperboard = make("clapper", "Clapperboard");
export const PencilLine = make("edit", "PencilLine");
export const Pencil = make("edit", "Pencil");
export const FilePenLine = make("edit", "FilePenLine");
export const SquarePen = make("edit", "SquarePen");
export const Grid2X2 = make("grid", "Grid2X2");
export const LayoutGrid = make("grid", "LayoutGrid");
export const CircleHelp = make("help", "CircleHelp");
export const HelpCircle = make("help", "HelpCircle");
export const Gift = make("gift", "Gift");
export const SlidersHorizontal = make("filter", "SlidersHorizontal");
export const Filter = make("filter", "Filter");
export const ShoppingBag = make("bag", "ShoppingBag");
export const Mic = make("mic", "Mic");
export const Layers3 = make("layers", "Layers3");
export const Layers = make("layers", "Layers");
export const Info = make("info", "Info");
export const Globe2 = make("global", "Globe2");
export const Globe = make("global", "Globe");
export const FolderOpen = make("folder", "FolderOpen");
export const Folder = make("folder", "Folder");
export const Eye = make("eye", "Eye");
export const Coins = make("coin", "Coins");
export const Wallet = make("wallet", "Wallet");
export const Star = make("star", "Star");
export const ScanLine = make("scan", "ScanLine");
export const Paintbrush2 = make("brush", "Paintbrush2");
export const Paintbrush = make("brush", "Paintbrush");
export const Brush = make("brush", "Brush");
export const Palette = make("brush", "Palette");
export const Eraser = make("eraser", "Eraser");
export const Trash2 = make("delete", "Trash2");
export const Trash = make("delete", "Trash");
export const UserRound = make("user", "UserRound");
export const User = make("user", "User");
export const UsersRound = make("team", "UsersRound");
export const Users = make("team", "Users");
export const Crown = make("vip", "Crown");
export const Bell = make("bell", "Bell");
export const BellRing = make("bell", "BellRing");
export const Megaphone = make("bell", "Megaphone");
export const Lock = make("lock", "Lock");
export const Share2 = make("share", "Share2");
export const Heart = make("heart", "Heart");
export const Mail = make("mail", "Mail");
export const Menu = make("menu", "Menu");
export const Shirt = make("shirt", "Shirt");
export const Store = make("store", "Store");
export const Calendar = make("calendar", "Calendar");
export const CalendarDays = make("calendar", "CalendarDays");
export const ZoomIn = make("zoom", "ZoomIn");
export const MoreHorizontal = make("more", "MoreHorizontal");
export const Ellipsis = make("more", "Ellipsis");
export const QrCode = make("qr", "QrCode");
export const LayoutDashboard = make("grid", "LayoutDashboard");
export const Settings2 = make("filter", "Settings2");
export const Settings = make("filter", "Settings");
export const ArrowUpRight = make("right", "ArrowUpRight");
export const CloudUpload = make("upload", "CloudUpload");
export const List = make("list", "List");
export const TimerReset = make("time", "TimerReset");
