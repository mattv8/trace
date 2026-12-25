import * as THREE from 'three'
import { LAST_STEP, type StepScale } from './fieldPicture'

// All results are drawn over the model without a depth test, in the order of their height. Their colours leave the shader as they
// are: no light, no tone mapping, no colour space.
const overlay = { transparent: true, depthTest: false, depthWrite: false, side: THREE.DoubleSide }

/** Millimetres of the board per CSS pixel. */
export interface Lens {
  /** Pixels of the canvas per CSS pixel. */
  uPixelRatio: { value: number }
  /** CSS height of the canvas. */
  uCanvasHeight: { value: number }
  /** At the point the camera looks at. */
  uMmPerPixel: { value: number }
}

const placed = 'gl_Position = projectionMatrix * modelViewMatrix * vec4(at, 1.0);'

/** The size of a CSS pixel in the length unit of the object, at a point of it. */
const pixelSize = `
  uniform float uCanvasHeight;
  float pixelSize(vec3 at) {
    return 2.0 * (projectionMatrix * modelViewMatrix * vec4(at, 1.0)).w / (projectionMatrix[1][1] * uCanvasHeight * length(modelMatrix[0].xyz));
  }`

/** The colours of a scale as a texture: one row for values in the usual direction, one for those against it. */
export function stepTexture(): THREE.DataTexture {
  return new THREE.DataTexture(new Uint8Array(2 * (LAST_STEP + 1) * 4), LAST_STEP + 1, 2)
}

/**
 * Copper with a value per point, coloured per pixel: colours mixed between two points would not be in the legend. `aTrack` as in
 * placesOnTracks: narrow tracks are drawn at least `leastPixels` wide and can be dashed.
 */
export function copperMaterial(lens: Lens, leastPixels: number, { isLog, factor, inverseLow }: StepScale, steps: THREE.DataTexture): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    ...overlay,
    uniforms: {
      ...lens, uOpacity: { value: 1 }, uLeast: { value: leastPixels }, uDash: { value: new THREE.Vector2() },
      uSteps: { value: steps }, uIsLog: { value: isLog }, uFactor: { value: factor }, uInverseLow: { value: inverseLow },
    },
    vertexShader: `
      attribute float aValue; attribute vec4 aTrack; uniform float uLeast;
      varying float vValue; varying float vAlong; varying float vOnTrack;
      ${pixelSize}
      void main() {
        vValue = aValue; vAlong = aTrack.w; vOnTrack = step(0.0, aTrack.w);
        float wider = aTrack.z > 0.0 ? max(uLeast * pixelSize(position) / aTrack.z - 1.0, 0.0) : 0.0;
        vec3 at = position + vec3(aTrack.x, 0.0, aTrack.y) * wider;
        ${placed}
      }`,
    fragmentShader: `
      uniform float uOpacity; uniform vec2 uDash; uniform sampler2D uSteps; uniform bool uIsLog; uniform float uFactor; uniform float uInverseLow;
      varying float vValue; varying float vAlong; varying float vOnTrack;
      void main() {
        if (uDash.x > 0.0 && vOnTrack > 0.99 && mod(vAlong, uDash.x) > uDash.y) discard;
        float size = abs(vValue);
        float exact = (uIsLog ? log(max(size * uInverseLow, 1e-30)) : size) * uFactor;
        vec4 colour = texelFetch(uSteps, ivec2(int(clamp(exact, 0.0, ${LAST_STEP}.0) + 0.5), vValue < 0.0 ? 1 : 0), 0);
        gl_FragColor = vec4(colour.rgb, colour.a * uOpacity);
      }`,
  })
}

/** Copper without a value: a cross-hatch. */
export function hatchMaterial({ uPixelRatio }: Lens, colour: THREE.Color): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    ...overlay,
    uniforms: { uOpacity: { value: 1 }, uColour: { value: colour }, uPixelRatio },
    vertexShader: 'void main() { gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `
      uniform float uOpacity; uniform vec3 uColour; uniform float uPixelRatio;
      void main() {
        vec2 at = gl_FragCoord.xy / uPixelRatio;
        float line = min(mod(at.x + at.y, 6.0), mod(at.x - at.y, 6.0));
        gl_FragColor = vec4(uColour, uOpacity * (line < 1.5 ? 1.0 : 0.25));
      }`,
  })
}

/** Cells with their own opacity. Clear cells have no colour, so they must not darken their neighbours. */
export function cellMaterial(cells: THREE.DataTexture): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    ...overlay,
    uniforms: { uOpacity: { value: 1 }, uCells: { value: cells } },
    vertexShader: 'varying vec2 vAt; void main() { vAt = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }',
    fragmentShader: `
      uniform float uOpacity; uniform sampler2D uCells; varying vec2 vAt;
      vec4 weighted(ivec2 cell, ivec2 size, float share) {
        vec4 colour = texelFetch(uCells, clamp(cell, ivec2(0), size - 1), 0);
        return vec4(colour.rgb * colour.a, colour.a) * share;
      }
      void main() {
        ivec2 size = textureSize(uCells, 0);
        vec2 at = vAt * vec2(size) - 0.5;
        ivec2 cell = ivec2(floor(at)); vec2 part = at - floor(at);
        vec4 sum = weighted(cell, size, (1.0 - part.x) * (1.0 - part.y)) + weighted(cell + ivec2(1, 0), size, part.x * (1.0 - part.y))
          + weighted(cell + ivec2(0, 1), size, (1.0 - part.x) * part.y) + weighted(cell + ivec2(1, 1), size, part.x * part.y);
        gl_FragColor = vec4(sum.a > 0.0 ? sum.rgb / sum.a : vec3(0.0), sum.a * uOpacity);
      }`,
  })
}

/** Barrels of one radius and height each, coloured whole. */
export function barrelMaterial(): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    ...overlay,
    uniforms: { uOpacity: { value: 1 } },
    vertexShader: `
      attribute vec4 aPlace; attribute float aRadius; attribute vec4 aColour; varying vec4 vColour;
      void main() {
        vColour = aColour;
        vec3 at = vec3(aPlace.x + position.x * aRadius, mix(aPlace.z, aPlace.w, position.y), aPlace.y + position.z * aRadius);
        ${placed}
      }`,
    fragmentShader: 'uniform float uOpacity; varying vec4 vColour; void main() { gl_FragColor = vec4(vColour.rgb, vColour.a * uOpacity); }',
  })
}

export const LINE_MODES = { solid: 0, dashed: 1, moving: 2, arrows: 3 } as const

/**
 * Lines that lie flat on the board with round ends. `uDash` is the length of a dash and of a dash with its gap: in mm for `dashed`, in
 * pixels for `moving`; for `arrows` the second value is the distance between two in mm.
 */
export function lineMaterial(lens: Lens, mode: keyof typeof LINE_MODES, look: { leastPixels: number; extraPixels?: number; dash?: [number, number] }): THREE.ShaderMaterial {
  return new THREE.ShaderMaterial({
    ...overlay,
    uniforms: {
      ...lens, uOpacity: { value: 1 }, uMode: { value: LINE_MODES[mode] }, uLeast: { value: look.leastPixels }, uExtra: { value: look.extraPixels ?? 0 },
      uDash: { value: new THREE.Vector2(...(look.dash ?? [1, 1])) },
    },
    vertexShader: `
      attribute vec3 aFrom; attribute vec3 aTo; attribute float aWidth; attribute vec4 aColour; attribute float aPhase;
      uniform float uLeast; uniform float uExtra;
      varying vec4 vColour; varying float vAlong; varying float vAside; varying float vLength; varying float vHalf; varying float vPhase; varying float vPixel;
      ${pixelSize}
      void main() {
        vPixel = pixelSize(mix(aFrom, aTo, position.x));
        vHalf = max(aWidth, uLeast * vPixel) * 0.5 + uExtra * 0.5 * vPixel;
        vLength = distance(aFrom, aTo);
        vec3 forward = vLength > 0.0 ? (aTo - aFrom) / vLength : vec3(1.0, 0.0, 0.0);
        float reach = vHalf + vPixel;
        vAlong = position.x * vLength + (position.x * 2.0 - 1.0) * reach;
        vAside = position.y * reach;
        vColour = aColour; vPhase = aPhase;
        vec3 at = aFrom + forward * vAlong + vec3(-forward.z, 0.0, forward.x) * vAside;
        ${placed}
      }`,
    fragmentShader: `
      uniform float uOpacity; uniform int uMode; uniform vec2 uDash; uniform float uMmPerPixel;
      varying vec4 vColour; varying float vAlong; varying float vAside; varying float vLength; varying float vHalf; varying float vPhase; varying float vPixel;
      float fromLine(float along, float end) { return length(vec2(max(max(-along, along - end), 0.0), vAside)); }
      void main() {
        if (vColour.a == 0.0) discard;
        float inside = vHalf - fromLine(vAlong, vLength);
        if (uMode == ${LINE_MODES.dashed}) {
          if (mod(vAlong, uDash.y) > uDash.x) discard;
        } else if (uMode == ${LINE_MODES.moving}) {
          if (vAlong < 0.0 || vAlong > vLength) discard;
          float place = mod(vAlong - vPhase * uMmPerPixel, uDash.y * uMmPerPixel);
          inside = vHalf - min(fromLine(place, uDash.x * uMmPerPixel), fromLine(place - uDash.y * uMmPerPixel, uDash.x * uMmPerPixel));
        } else if (uMode == ${LINE_MODES.arrows}) {
          float place = mod(vAlong * sign(vPhase), uDash.y) - uDash.y * 0.5 + vHalf;
          if (vAlong < 0.0 || vAlong > vLength || place < 0.0 || place > 2.0 * vHalf) discard;
          inside = vHalf - 0.5 * place - abs(vAside);
        }
        float cover = clamp(inside / vPixel + 0.5, 0.0, 1.0);
        if (cover == 0.0) discard;
        gl_FragColor = vec4(vColour.rgb, vColour.a * uOpacity * cover);
      }`,
  })
}
