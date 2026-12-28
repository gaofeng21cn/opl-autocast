import type { Stage } from "./stage";
export type Point = { x: number; y: number };
export type Rect = Point & { w: number; h: number; name?: string };
export type Pose = Point & {
  scale?: number;
  rotation?: number;
  opacity?: number;
};
export type Camera = Point & { zoom: number; rotation?: number };
export type Asset = {
  asset_id: string;
  path: string;
  visual_layer?: 'character' | 'person' | 'human' | 'real_person' | 'medical_diagram' | string;
  scale_scene_role?: 'real_person' | 'diagram_exception' | string;
  scale_mode?: 'world_scale' | 'diagrammatic_structure' | 'magnified_detail' | 'data_visualization' | 'symbolic_metaphor' | 'document_flat' | 'screen_content' | string;
  diagram_class?: string;
  registration?: {
    pivot?: Point;
    anchors?: Record<string, Point>;
    front?: number[][];
  };
  human_scale?: {
    nominal_height_cm: number;
    scale_family?: string;
    pose?: string;
    measurement?: string;
    subject?: string;
    calibration?: {
      status: 'calibrated' | 'pending';
      source_sha256: string;
      source_size: { width: number; height: number };
      from: Point;
      to: Point;
      span_cm: number;
      basis: string;
    };
  };
};
export type EvidenceReference = {
  index?: number;
  idxLabel?: string;
  badge?: string;
  citation: string;
  detail?: string;
};
export type Beat = {
  id: string;
  title: string;
  start: number;
  end: number;
  events: Record<string, number>;
  performance?: ActingCue[];
  styleId?: string;
  evidenceRef?: string;
};
export type ActingCue = {
  actor_id: string;
  asset_id: string;
  event: string;
  offset?: number;
  pose: string;
};
export type ActingState = {
  actor_id: string;
  asset_id: string;
  event: string;
  pose: string;
  previous_pose?: string;
  transition: number;
  elapsed: number;
  previous_elapsed?: number;
  frame?: number;
  previous_frame?: number;
  source_rect?: [number, number, number, number];
  composition?: 'transparent_pose' | 'full_scene_cell';
};
export type ActingProfile = {
  actor_id: string;
  asset_id: string;
  composition: 'transparent_pose' | 'full_scene_cell';
  grid: { columns: number; rows: number; gutter?: number };
  poses: Record<string, { frames: number[]; keys: number[] }>;
  destination: { x: number; y: number; w: number; h: number };
};
export type Sound = {
  shot: string;
  event: string;
  kind: string;
  asset_id?: string;
  gain?: number;
  offset?: number;
};
export type Cue = {
  start: number;
  end: number;
  text: string;
  subtext?: string;
  lang?: string;
  langBadge?: string;
  evidenceRef?: string;
  speaker?: string;
  speakerLabel?: string;
  speakerAccent?: string;
};
export type Score = {
  fps: number;
  duration: number;
  shots: Beat[];
  cues: Cue[];
  sounds: Sound[];
  references?: EvidenceReference[];
  style?: AnimationStyleSelection;
};
export type AnimationStyleSelection = {
  styleId?: string;
  appliedStyleId?: string;
  renderer?: string;
  styleProfileRef?: string;
};
export type ShotContext = {
  stage: Stage;
  t: number;
  globalTime: number;
  beat: Beat;
  score?: Score;
  performanceStates: ActingState[];
  actingProfiles: Record<string, ActingProfile>;
  clean: boolean;
};
export type PaperTransitionKind = "none" | "page_turn" | "curtain_wipe" | "origami_cut";
export type ShotTransitionSpec = {
  kind: PaperTransitionKind;
  duration?: number;
  direction?: "left" | "right";
};
export type Shot = {
  id: string;
  render: (ctx: ShotContext) => void;
  camera?: (ctx: ShotContext) => Camera;
  /**
   * Foreground depth. `theatre` sweeps a torn paper leaf in front of the
   * subject; `flat` keeps the legacy single-plane framing; a number scales it.
   */
  depth?: "theatre" | "flat" | number;
  /**
   * Optional deterministic paper-craft transition played on the stage area (y=0..562)
   * when entering this shot from the previous shot. Bottom walnut subtitle apron stays steady.
   */
  transitionIn?: ShotTransitionSpec;
};
export type Brand = {
  text: string;
  ink: string;
  accent: string;
  paper: string;
};
export type Layout = { subjects: Rect[]; text: Rect[]; subtitle?: Rect; brand?: Rect };
declare global {
  interface Window {
    __ready: Promise<void>;
    __seek: (t: number) => void;
    __total: number;
    __cuts: number[];
    __state: {
      scene: number;
      time: number;
      localTime: number;
      shot: string;
      progress: number;
      events: Record<string, number>;
      performance: ActingState[];
    };
    __layout: Layout;
    __score: Score;
    __kitVersion: string;
    __rendererId?: string;
    __styleId?: string;
    __requestedStyleId?: string;
  }
}
