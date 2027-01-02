import type { Shot } from "./types";
import type { PuppetRigSpec } from "./puppetRig";
import {
  drawPapercutTableStage,
  drawPapercutRadialBackdrop,
  drawPapercutClinicFullRoom,
  drawFittedStageHeading,
  drawEvidenceDossierCard,
} from "./papercutStage";
import {
  cameraPushIn,
  cameraPullBack,
  cameraPanFollow,
  cameraTwoPointRack,
  cameraTabletopDrift,
  cameraPunchIn,
  cameraImpactShake,
  cameraComicPanelSweep,
} from "./cameraDirector";
import type { ArticulatedRigSpec } from "./articulatedRig";
import { drawArticulatedRig, drawComposableAssembly } from "./articulatedRig";
import {
  actStagePuppet,
  drawAnchoredObjectTag,
  registerShotLayoutFrame,
  drawOpenChronicleCodex,
  drawUnfoldingExpeditionMap,
  drawArticulatedBalanceScale,
  drawPeelingStrataCutaway,
  drawMagnifyingLoupeInspection,
  drawUnrollingChronologyScroll,
  drawSplitWorldTornCompare,
  drawCausalDominoWorkbench,
  drawDetectiveEvidenceBoard,
  drawKineticDialAndRevealStage,
  drawNarrativePointCard,
  drawChapterScrollInterlude,
  drawComicPanelStrip,
  drawStoryPuppetTheatreStage,
  drawStoryMapRoute,
  drawSplitContrastStage,
  drawArtifactLedgerBoard,
  drawIllustratedStoryStage,
  drawParallaxDioramaStage,
} from "./theatreDirector";
import {
  drawBespokeCelestialSupernovaAstrolabe,
  drawBespokeMaritimeVoyageCurrents,
  drawBespokeStratigraphyExcavationTrench,
  drawBespokeArchitecturalVaultAndGrid,
  drawBespokeMetallurgyCrucibleForge,
  drawBespokePhoneticWaveAndScriptStone,
  drawBespokeArterialPulseHemodynamics,
  drawBespokeNephronIonExchangePump,
  drawBespokeMucosalBarrierAndImmuneShield,
} from "./bespokeCanvasScenes";

type Pt = { x: number; y: number };

export interface SceneIrTag {
  text: string;
  fromSlot?: string;
  fromPt: Pt;
  toPt: Pt;
  accent?: string;
  at?: number;
}

export interface SceneIrShot {
  id: string;
  depth?: "theatre" | "flat";
  transitionIn?: Record<string, unknown>;
  camera: { kind: string; args: unknown[] };
  backdrop?: { kind: "warm_desk" | "radial" | "clinic"; c1?: string; c2?: string; cx?: number; cy?: number; h?: number };
  heading?: string;
  dark?: boolean;
  blocking?: string;
  rigIndex?: number;
  mechanism?: { fn: string; props: Record<string, unknown>; focusA?: string | Pt; focusB?: string | Pt };
  tags?: SceneIrTag[];
  puppet?: Record<string, unknown>;
}

export interface SceneIrV1 {
  schema: "autocast_scene_ir/v1";
  shots: SceneIrShot[];
}

const CAMERA_FNS: Record<string, (...args: any[]) => any> = {
  push_in: cameraPushIn,
  pull_back: cameraPullBack,
  pan_follow: cameraPanFollow,
  two_point_rack: cameraTwoPointRack,
  tabletop_drift: cameraTabletopDrift,
  punch_in: cameraPunchIn,
  impact_shake: cameraImpactShake,
  comic_panel_sweep: cameraComicPanelSweep,
};

const MECHANISM_FNS: Record<string, (c: any, props: any) => any> = {
  drawEvidenceDossierCard,
  drawComposableAssembly,
  drawOpenChronicleCodex,
  drawUnfoldingExpeditionMap,
  drawArticulatedBalanceScale,
  drawPeelingStrataCutaway,
  drawMagnifyingLoupeInspection,
  drawUnrollingChronologyScroll,
  drawSplitWorldTornCompare,
  drawCausalDominoWorkbench,
  drawDetectiveEvidenceBoard,
  drawKineticDialAndRevealStage,
  drawNarrativePointCard,
  drawChapterScrollInterlude,
  drawComicPanelStrip,
  drawStoryPuppetTheatreStage,
  drawStoryMapRoute,
  drawSplitContrastStage,
  drawArtifactLedgerBoard,
  drawIllustratedStoryStage,
  drawParallaxDioramaStage,
  drawBespokeCelestialSupernovaAstrolabe,
  drawBespokeMaritimeVoyageCurrents,
  drawBespokeStratigraphyExcavationTrench,
  drawBespokeArchitecturalVaultAndGrid,
  drawBespokeMetallurgyCrucibleForge,
  drawBespokePhoneticWaveAndScriptStone,
  drawBespokeArterialPulseHemodynamics,
  drawBespokeNephronIonExchangePump,
  drawBespokeMucosalBarrierAndImmuneShield,
};

function resolvePt(ref: string | Pt | undefined, res: any): Pt | undefined {
  if (!ref) return undefined;
  if (typeof ref !== "string") return ref;
  return res?.[ref] ?? undefined;
}

export function interpretSceneIr(
  ir: SceneIrV1,
  ctx: { hostRig: PuppetRigSpec; articulatedRigs?: ArticulatedRigSpec[] },
): Shot[] {
  const rigs = ctx.articulatedRigs ?? [];
  return ir.shots.map((s) => {
    const camFn = CAMERA_FNS[s.camera.kind] ?? cameraTabletopDrift;
    return {
      id: s.id,
      depth: s.depth ?? "theatre",
      ...(s.transitionIn ? { transitionIn: s.transitionIn } : {}),
      camera: camFn(...(s.camera.args ?? [])),
      render(c: any) {
        const bd = s.backdrop;
        if (bd?.kind === "radial") {
          drawPapercutRadialBackdrop(c, bd.c1 ?? "#132235", bd.c2 ?? "#294866", bd.cx ?? 640, bd.cy ?? 300);
        } else if (bd?.kind === "clinic") {
          drawPapercutClinicFullRoom(c, bd.h ?? 558);
        } else if (bd?.kind === "warm_desk") {
          drawPapercutTableStage(c, "warm_desk");
        }
        if (s.blocking) registerShotLayoutFrame(c, s.blocking as any);
        if (s.heading) drawFittedStageHeading(c, s.heading, { dark: Boolean(s.dark) });

        let res: any = null;
        if (s.mechanism?.fn === "drawArticulatedRig") {
          const rigSpec = rigs[s.rigIndex ?? 0];
          if (rigSpec) res = drawArticulatedRig(c, rigSpec, s.mechanism.props as any);
        } else if (s.mechanism) {
          const fn = MECHANISM_FNS[s.mechanism.fn];
          if (fn) res = fn(c, s.mechanism.props);
        }

        for (const tag of s.tags ?? []) {
          const from = (tag.fromSlot && res?.[tag.fromSlot]) || tag.fromPt;
          drawAnchoredObjectTag(c, tag.text, from, tag.toPt, {
            accent: tag.accent ?? "#1f6356",
            at: tag.at ?? 0.32,
          });
        }

        if (s.puppet) {
          const focusTarget = resolvePt(s.mechanism?.focusA, res) ?? (s.puppet.focusTarget as Pt | undefined);
          const secondaryTarget = resolvePt(s.mechanism?.focusB, res) ?? (s.puppet.secondaryTarget as Pt | undefined);
          actStagePuppet(c, {
            ...s.puppet,
            rig: ctx.hostRig,
            ...(focusTarget ? { focusTarget } : {}),
            ...(secondaryTarget ? { secondaryTarget } : {}),
          } as any);
        }
      },
    } as Shot;
  });
}
