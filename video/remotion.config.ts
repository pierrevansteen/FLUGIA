// Réglages de rendu repris de video-shotcraft (template/remotion.config.ts) : images JPEG, rendu GL ANGLE.
import { Config } from "@remotion/cli/config";

Config.setVideoImageFormat("jpeg");
Config.setOverwriteOutput(true);
Config.setChromiumOpenGlRenderer("angle");
