bl_info = {
    "name": "Quick Preview",
    "blender": (4, 0, 0),
    "category": "Sequencer",
    "author": "Binz1 Animation",
    "version": (1, 0),
    "description": "Quick Preview VSE timeline to MP4 (H.264 + AAC) with pre-render dialog (frame range + resolution).",
}

import bpy
import os
import subprocess
import sys
import gpu
import blf
from gpu_extras.batch import batch_for_shader
from bpy.props import IntProperty, EnumProperty

# Globals used by draw handler / modal
draw_handler = None
progress = 0.0
frame_current = 0
frame_end = 0
cancel_button_area = (0, 0, 0, 0)
cancel_requested = False


# -------------------------
# Settings popup (dialog)
# -------------------------
class SEQUENCER_OT_quick_preview_settings(bpy.types.Operator):
    bl_idname = "sequencer.quick_preview_settings"
    bl_label = "Quick Preview Settings"
    bl_description = "Open quick preview dialog with frame range and resolution settings"
    bl_options = {'REGISTER', 'INTERNAL'}

    frame_start: IntProperty(name="From", default=1)
    frame_end: IntProperty(name="To", default=250)
    resolution_percentage: EnumProperty(
        name="Resolution",
        items=[
            ('25', "25%", ""),
            ('50', "50%", ""),
            ('75', "75%", ""),
            ('100', "100%", "")
        ],
        default='100'
    )

    def invoke(self, context, event):
        scene = context.scene
        self.frame_start = scene.frame_start
        self.frame_end = scene.frame_end
        res = int(scene.render.resolution_percentage)
        self.resolution_percentage = str(res) if str(res) in ('25','50','75','100') else '100'
        return context.window_manager.invoke_props_dialog(self, width=340)

    def draw(self, context):
        layout = self.layout
        row = layout.row(align=True)
        row.prop(self, "frame_start")
        row.prop(self, "frame_end")
        layout.separator()
        layout.prop(self, "resolution_percentage", text="Resolution")

    def execute(self, context):
        bpy.ops.sequencer.quick_preview_modal(
            'INVOKE_DEFAULT',
            frame_start=self.frame_start,
            frame_end=self.frame_end,
            resolution_percentage=int(self.resolution_percentage)
        )
        return {'FINISHED'}


# -------------------------
# Modal render operator (overlay + cancel)
# -------------------------
class SEQUENCER_OT_quick_preview_modal(bpy.types.Operator):
    bl_idname = "sequencer.quick_preview_modal"
    bl_label = "Quick Render (Modal)"
    bl_description = "Open quick preview dialog with frame range and resolution settings"
    bl_options = {'REGISTER', 'INTERNAL'}

    frame_start: IntProperty()
    frame_end: IntProperty()
    resolution_percentage: IntProperty()

    _timer = None
    _output_path = ""
    _old_settings = None

    def invoke(self, context, event):
        global progress, frame_current, frame_end, cancel_requested

        blend_path = bpy.data.filepath
        if not blend_path:
            self.report({'ERROR'}, "Save the .blend file first.")
            return {'CANCELLED'}

        temp_dir = os.path.join(os.path.dirname(blend_path), ".tempquickpreview")
        os.makedirs(temp_dir, exist_ok=True)
        self._output_path = os.path.join(temp_dir, "quickpreview.mp4")

        scene = context.scene
        frame_current = scene.frame_current
        frame_end = self.frame_end
        progress = 0.0
        cancel_requested = False

        self._old_settings = {
            "file_format": scene.render.image_settings.file_format,
            "ffmpeg_format": scene.render.ffmpeg.format,
            "vcodec": scene.render.ffmpeg.codec,
            "acodec": scene.render.ffmpeg.audio_codec,
            "audio_channels": scene.render.ffmpeg.audio_channels,
            "crf": scene.render.ffmpeg.constant_rate_factor,
            "filepath": scene.render.filepath,
            "resolution_percentage": scene.render.resolution_percentage,
            "frame_start": scene.frame_start,
            "frame_end": scene.frame_end
        }

        scene.frame_start = int(self.frame_start)
        scene.frame_end = int(self.frame_end)
        scene.render.resolution_percentage = int(self.resolution_percentage)

        scene.render.image_settings.file_format = 'FFMPEG'
        scene.render.ffmpeg.format = 'MPEG4'
        scene.render.ffmpeg.codec = 'H264'
        scene.render.ffmpeg.audio_codec = 'AAC'
        scene.render.ffmpeg.audio_channels = 'STEREO'
        scene.render.ffmpeg.constant_rate_factor = 'MEDIUM'
        scene.render.filepath = self._output_path

        self._add_draw_handler()

        wm = context.window_manager
        self._timer = wm.event_timer_add(0.1, window=context.window)
        wm.modal_handler_add(self)

        bpy.ops.render.render('INVOKE_DEFAULT', animation=True)
        return {'RUNNING_MODAL'}

    def modal(self, context, event):
        global progress, frame_current, frame_end, cancel_requested, cancel_button_area

        if event.type == 'LEFTMOUSE' and event.value == 'PRESS':
            try:
                mx, my = event.mouse_region_x, event.mouse_region_y
                x, y, w, h = cancel_button_area
                if x <= mx <= x + w and y <= my <= y + h:
                    cancel_requested = True
                    try:
                        bpy.ops.render.cancel()
                    except Exception:
                        pass
                    self._finish(context, cancelled=True)
                    return {'CANCELLED'}
            except Exception:
                pass

        if event.type == 'TIMER':
            if cancel_requested:
                try:
                    bpy.ops.render.cancel()
                except Exception:
                    pass
                self._finish(context, cancelled=True)
                return {'CANCELLED'}

            if not bpy.app.is_job_running('RENDER'):
                self._finish(context)
                return {'FINISHED'}

            try:
                frame_current = context.scene.frame_current
                total_frames = max(1, (self.frame_end - context.scene.frame_start + 1))
                progress = max(0.0, min(1.0, (frame_current - context.scene.frame_start) / total_frames))
            except Exception:
                pass

        return {'RUNNING_MODAL'}

    def _add_draw_handler(self):
        global draw_handler
        draw_handler = bpy.types.SpaceSequenceEditor.draw_handler_add(
            draw_progress_overlay, (), 'WINDOW', 'POST_PIXEL'
        )

    def _finish(self, context, cancelled=False):
        global draw_handler, progress, cancel_button_area

        wm = context.window_manager
        try:
            if self._timer:
                wm.event_timer_remove(self._timer)
        except Exception:
            pass

        if draw_handler:
            try:
                bpy.types.SpaceSequenceEditor.draw_handler_remove(draw_handler, 'WINDOW')
            except Exception:
                pass
        draw_handler = None

        scene = context.scene
        old = self._old_settings
        try:
            scene.render.image_settings.file_format = old["file_format"]
            scene.render.ffmpeg.format = old["ffmpeg_format"]
            scene.render.ffmpeg.codec = old["vcodec"]
            scene.render.ffmpeg.audio_codec = old["acodec"]
            scene.render.ffmpeg.audio_channels = old["audio_channels"]
            scene.render.ffmpeg.constant_rate_factor = old["crf"]
            scene.render.filepath = old["filepath"]
            scene.render.resolution_percentage = old["resolution_percentage"]
            scene.frame_start = old["frame_start"]
            scene.frame_end = old["frame_end"]
        except Exception:
            pass

        progress = 0.0
        cancel_button_area = (0, 0, 0, 0)

        if not cancelled:
            try:
                import time
                time.sleep(0.3)

                if os.path.exists(self._output_path):
                    if os.name == 'nt':
                        os.startfile(self._output_path)
                    else:
                        subprocess.call(['open' if sys.platform == 'darwin' else 'xdg-open', self._output_path])
                else:
                    print(f"File not found: {self._output_path}")
            except Exception as e:
                print(f"Failed to open video: {e}")


# -------------------------
# Draw overlay
# -------------------------
def draw_progress_overlay():
    global progress, frame_current, frame_end, cancel_button_area

    try:
        region = bpy.context.region
        width = region.width
        height = region.height
    except Exception:
        width = 1200
        height = 800

    box_w, box_h = 420, 140
    box_x = int((width - box_w) / 2)
    box_y = int((height - box_h) / 2)

    shader = gpu.shader.from_builtin('2D_UNIFORM_COLOR')

    coords = [(box_x, box_y), (box_x + box_w, box_y),
              (box_x + box_w, box_y + box_h), (box_x, box_y + box_h)]
    batch = batch_for_shader(shader, 'TRI_FAN', {"pos": coords})
    gpu.state.blend_set('ALPHA')
    shader.bind()
    shader.uniform_float("color", (0.0, 0.0, 0.0, 0.7))
    batch.draw(shader)

    bar_margin = 20
    bar_height = 28
    bar_x = box_x + bar_margin
    bar_y = box_y + 60
    bar_total_w = box_w - 2 * bar_margin
    filled_w = int(max(0.0, min(1.0, progress)) * bar_total_w)

    bar_coords = [(bar_x, bar_y), (bar_x + filled_w, bar_y),
                  (bar_x + filled_w, bar_y + bar_height), (bar_x, bar_y + bar_height)]
    shader.uniform_float("color", (0.14, 0.54, 1.0, 1.0))
    batch_bar = batch_for_shader(shader, 'TRI_FAN', {"pos": bar_coords})
    batch_bar.draw(shader)

    font_id = 0
    blf.size(font_id, 16, 72)
    blf.color(font_id, 1.0, 1.0, 1.0, 1.0)
    text = f"Quick Rendering... Frame {frame_current} / {frame_end}"
    blf.position(font_id, box_x + 20, box_y + box_h - 34, 0)
    blf.draw(font_id, text)

    cancel_w, cancel_h = 120, 28
    cancel_x = box_x + int((box_w - cancel_w) / 2)
    cancel_y = box_y + 16
    cancel_button_area = (cancel_x, cancel_y, cancel_w, cancel_h)

    cancel_coords = [(cancel_x, cancel_y), (cancel_x + cancel_w, cancel_y),
                     (cancel_x + cancel_w, cancel_y + cancel_h), (cancel_x, cancel_y + cancel_h)]
    shader.uniform_float("color", (0.82, 0.20, 0.20, 1.0))
    batch_cancel = batch_for_shader(shader, 'TRI_FAN', {"pos": cancel_coords})
    batch_cancel.draw(shader)

    blf.size(font_id, 14, 72)
    blf.color(font_id, 1.0, 1.0, 1.0, 1.0)
    blf.position(font_id, cancel_x + 20, cancel_y + 6, 0)
    blf.draw(font_id, "Cancel")


# -------------------------
# Header button (in VSE)
# -------------------------
def draw_quick_preview_button(self, context):
    layout = self.layout
    layout.operator("sequencer.quick_preview_settings", text="Quick Preview", icon='RENDER_ANIMATION')


# -------------------------
# Register
# -------------------------
classes = (
    SEQUENCER_OT_quick_preview_settings,
    SEQUENCER_OT_quick_preview_modal,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.SEQUENCER_HT_header.append(draw_quick_preview_button)


def unregister():
    bpy.types.SEQUENCER_HT_header.remove(draw_quick_preview_button)
    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass


if __name__ == "__main__":
    register()
