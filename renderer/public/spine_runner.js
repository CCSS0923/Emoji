/* Spine 4.2 WebGL frame renderer using official @esotericsoftware/spine-webgl */

function loadImage(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => resolve(img);
    img.onerror = (e) => reject(new Error(`Failed to load image: ${url}`));
    img.src = url;
  });
}

function canvasToPngBlob(canvas) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error("canvas.toBlob returned null"));
    }, "image/png");
  });
}

export class SpineRunner {
  constructor(outputSize) {
    this.outputSize = outputSize;
    this.canvas = document.createElement("canvas");
    this.canvas.width = outputSize;
    this.canvas.height = outputSize;
    document.body.appendChild(this.canvas);

    spine.GLTexture.DISABLE_UNPACK_PREMULTIPLIED_ALPHA_WEBGL = true;

    const gl = this.canvas.getContext("webgl", {
      alpha: true,
      premultipliedAlpha: true,
      antialias: true,
      preserveDrawingBuffer: true,
    });
    if (!gl) {
      throw new Error("WebGL context creation failed");
    }
    this.gl = gl;
    this.context = new spine.ManagedWebGLRenderingContext(gl);
    this.sceneRenderer = new spine.SceneRenderer(this.canvas, this.context, true);
    this.sceneRenderer.skeletonRenderer.pmaAdditiveBatching = false;

    // 2D readback canvas synchronously un-premultiplies and flips WebGL output into straight RGBA
    this.readCanvas = document.createElement("canvas");
    this.readCanvas.width = outputSize;
    this.readCanvas.height = outputSize;
    this.readCtx = this.readCanvas.getContext("2d", { willReadFrequently: true });
  }

  async renderJob(job, postRawFrames) {
    const [atlasText, skeletonJson] = await Promise.all([
      fetch(`/work/spine/${encodeURIComponent(job.atlasFile)}`).then((r) => {
        if (!r.ok) throw new Error(`Atlas HTTP ${r.status}: ${job.atlasFile}`);
        return r.text();
      }),
      fetch(`/work/spine/${encodeURIComponent(job.jsonFile)}`).then((r) => {
        if (!r.ok) throw new Error(`JSON HTTP ${r.status}: ${job.jsonFile}`);
        return r.json();
      }),
    ]);

    const atlas = new spine.TextureAtlas(atlasText);
    const glTextures = [];
    try {
      for (const page of atlas.pages) {
        const img = await loadImage(`/work/spine/${encodeURIComponent(page.name)}`);
        const glTex = new spine.GLTexture(this.context, img, false);
        glTextures.push(glTex);
        page.setTexture(glTex);
      }

      const pma = atlas.pages.length > 0 ? Boolean(atlas.pages[0].pma) : false;
      this.sceneRenderer.skeletonRenderer.premultipliedAlpha = pma;

      const attachmentLoader = new spine.AtlasAttachmentLoader(atlas);
      const skelLoader = new spine.SkeletonJson(attachmentLoader);
      const skeletonData = skelLoader.readSkeletonData(skeletonJson);

      const skeleton = new spine.Skeleton(skeletonData);
      if (job.skin && job.skin.length > 0) {
        const foundSkin = skeletonData.findSkin(job.skin);
        if (foundSkin) skeleton.setSkin(foundSkin);
      }
      skeleton.scaleX = job.flipX ? -1 : 1;
      skeleton.scaleY = job.flipY ? -1 : 1;
      if (Array.isArray(job.color) && job.color.length === 4) {
        skeleton.color.set(job.color[0], job.color[1], job.color[2], job.color[3]);
      }
      skeleton.setToSetupPose();
      skeleton.updateWorldTransform(spine.Physics.update);

      const anim = skeletonData.findAnimation(job.animation) || skeletonData.animations[0];
      if (!anim) {
        throw new Error(`No animation found for ${job.name}`);
      }

      const timeScale = job.timeScale && job.timeScale > 0 ? job.timeScale : 1.0;
      const rawDuration = anim.duration > 0 ? anim.duration : 1.0;
      const realDuration = rawDuration / timeScale;
      const fps = job.fps || 25;
      const frameCount = Math.max(2, Math.round(realDuration * fps));

      const stateData = new spine.AnimationStateData(skeletonData);
      const state = new spine.AnimationState(stateData);
      state.timeScale = timeScale;

      // Pass 1: Compute union skeleton bounds across all frames (for fallback & sanity check)
      const offset = new spine.Vector2();
      const size = new spine.Vector2();
      const temp = [];
      let minX = Infinity,
        minY = Infinity,
        maxX = -Infinity,
        maxY = -Infinity;

      state.setAnimation(0, anim.name, true);
      for (let i = 0; i < frameCount; i++) {
        const dt = i === 0 ? 0 : 1.0 / fps;
        state.update(dt);
        state.apply(skeleton);
        skeleton.update(dt);
        skeleton.updateWorldTransform(spine.Physics.update);
        skeleton.getBounds(offset, size, temp);
        if (size.x > 0 && size.y > 0 && isFinite(offset.x) && isFinite(offset.y)) {
          minX = Math.min(minX, offset.x);
          minY = Math.min(minY, offset.y);
          maxX = Math.max(maxX, offset.x + size.x);
          maxY = Math.max(maxY, offset.y + size.y);
        }
      }

      // Decide viewport (prefer exact Unity RectMask2D viewport if it overlaps skeleton bounds)
      let vp = job.viewport;
      let useScissor = false;
      if (vp && vp.w > 0 && vp.h > 0 && isFinite(minX)) {
        const overlaps =
          vp.x < maxX && vp.x + vp.w > minX && vp.y < maxY && vp.y + vp.h > minY;
        if (!overlaps) {
          vp = null;
        } else {
          useScissor = true;
        }
      } else {
        vp = null;
      }

      if (!vp) {
        if (!isFinite(minX) || maxX <= minX || maxY <= minY) {
          minX = -256;
          minY = -256;
          maxX = 256;
          maxY = 256;
        }
        const bw = maxX - minX;
        const bh = maxY - minY;
        const pad = Math.max(bw, bh) * 0.05;
        vp = {
          x: minX - pad,
          y: minY - pad,
          w: bw + pad * 2,
          h: bh + pad * 2,
        };
      }

      // Fit viewport cleanly into square outputSize x outputSize canvas preserving aspect ratio
      const side = Math.max(vp.w, vp.h);
      const cx = vp.x + vp.w * 0.5;
      const cy = vp.y + vp.h * 0.5;

      const outSize = this.outputSize;
      const gl = this.gl;
      this.canvas.width = outSize;
      this.canvas.height = outSize;
      gl.viewport(0, 0, outSize, outSize);

      this.sceneRenderer.camera.setViewport(side, side);
      this.sceneRenderer.camera.position.x = cx;
      this.sceneRenderer.camera.position.y = cy;
      this.sceneRenderer.camera.zoom = 1.0;
      this.sceneRenderer.camera.update();

      // Compute scissor rectangle in canvas pixel coordinates if RectMask2D is active
      let scX = 0,
        scY = 0,
        scW = outSize,
        scH = outSize;
      if (useScissor) {
        const pxPerUnit = outSize / side;
        scW = Math.max(1, Math.round(vp.w * pxPerUnit));
        scH = Math.max(1, Math.round(vp.h * pxPerUnit));
        scX = Math.max(0, Math.round((outSize - scW) * 0.5));
        scY = Math.max(0, Math.round((outSize - scH) * 0.5));
      }

      // Pass 2: Reset animation cleanly and render every frame synchronously into one RGBA buffer
      skeleton.setToSetupPose();
      const renderState = new spine.AnimationState(stateData);
      renderState.timeScale = timeScale;
      renderState.setAnimation(0, anim.name, true);

      const frameBytes = outSize * outSize * 4;
      const allFrames = new Uint8Array(frameCount * frameBytes);
      const rctx = this.readCtx;

      for (let i = 0; i < frameCount; i++) {
        const dt = i === 0 ? 0 : 1.0 / fps;
        renderState.update(dt);
        renderState.apply(skeleton);
        skeleton.update(dt);
        skeleton.updateWorldTransform(spine.Physics.update);

        gl.disable(gl.SCISSOR_TEST);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);

        if (useScissor) {
          gl.enable(gl.SCISSOR_TEST);
          gl.scissor(scX, scY, scW, scH);
        }

        this.sceneRenderer.begin();
        this.sceneRenderer.drawSkeleton(skeleton);
        this.sceneRenderer.end();

        if (useScissor) {
          gl.disable(gl.SCISSOR_TEST);
        }
        gl.finish();

        rctx.clearRect(0, 0, outSize, outSize);
        rctx.drawImage(this.canvas, 0, 0);
        const px = rctx.getImageData(0, 0, outSize, outSize).data;
        allFrames.set(px, i * frameBytes);
      }

      await postRawFrames(job.name, allFrames);

      return {
        status: "ok",
        kind: "spine",
        name: job.name,
        frameCount,
        width: outSize,
        height: outSize,
        duration: Number(realDuration.toFixed(4)),
        fps,
      };
    } finally {
      for (const t of glTextures) {
        try {
          t.dispose();
        } catch {}
      }
      atlas.dispose();
    }
  }
}
