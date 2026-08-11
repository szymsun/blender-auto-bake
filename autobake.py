bl_info = {
    "name": "Auto Bake",
    "author": "szymsun",
    "version": (1, 4, 0),
    "blender": (4, 0, 0),
    "location": "Edit > Preferences > Add-ons OR 3D View Context Menu",
    "description": "Modal Bake Diffuse, Roughness, Normal, and Metallic maps with configurable preferences",
    "category": "Render",
}

import bpy
import os
import random
import colorsys

# --- ADD-ON PREFERENCES PANEL ---
class AutoBakeAddonPreferences(bpy.types.AddonPreferences):
    bl_idname = __name__

    texture_resolution: bpy.props.EnumProperty(
        name="Texture Resolution",
        description="Default resolution for baked texture maps",
        items=[
            ('1024', "1024 x 1024 (1K)", "1K Resolution"),
            ('2048', "2048 x 2048 (2K)", "2K Resolution"),
            ('4096', "4096 x 4096 (4K)", "4K Resolution"),
            ('8192', "8192 x 8192 (8K)", "8K Resolution"),
        ],
        default='2048'
    )

    bake_samples: bpy.props.IntProperty(
        name="Cycles Samples",
        description="Number of render samples used during baking",
        default=128,
        min=1,
        max=4096
    )

    uv_margin: bpy.props.FloatProperty(
        name="UV Island Margin",
        description="Margin space between islands when repacking UVs",
        default=0.02,
        min=0.0,
        max=0.5,
        precision=3
    )

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Bake Quality Settings", icon='PREFERENCES')
        box.prop(self, "texture_resolution")
        box.prop(self, "bake_samples")
        box.prop(self, "uv_margin")


# --- MODAL BAKE OPERATOR ---
class OBJECT_OT_auto_bake_modal(bpy.types.Operator):
    bl_idname = "object.auto_bake_all_maps"
    bl_label = "Auto Bake All Maps (Multi-Mat)"
    bl_description = "Bake Diffuse, Roughness, Normal, and Metallic to single textures with progress tracking"
    bl_options = {'REGISTER', 'UNDO'}

    use_face_id_colors: bpy.props.BoolProperty(
        name="Generate Face ID Colors",
        description="Assign a unique color to every single mesh face before baking Diffuse",
        default=False
    )

    _timer = None
    _queue = []
    _total_steps = 0
    _current_step = 0
    _dir_path = ""
    _obj = None
    _img_size = 2048
    _samples = 128
    _margin = 0.02

    @classmethod
    def poll(cls, context):
        obj = context.active_object
        if not obj or obj.type != 'MESH' or not obj.data.materials:
            return False
        return len(obj.data.materials) >= 1

    def execute(self, context):
        return self.start_modal(context)

    def invoke(self, context, event):
        return self.start_modal(context)

    def start_modal(self, context):
        self._obj = context.active_object
        self._timer = None
        self._queue = []
        self._total_steps = 0
        self._current_step = 0

        # Load settings from Add-on Preferences
        prefs = context.preferences.addons.get(__name__)
        if prefs:
            self._img_size = int(prefs.preferences.texture_resolution)
            self._samples = prefs.preferences.bake_samples
            self._margin = prefs.preferences.uv_margin

        maps_to_bake = [
            ('DIFFUSE', '_Diffuse', 'sRGB'),
            ('ROUGHNESS', '_Roughness', 'Non-Color'),
            ('NORMAL', '_Normal', 'Non-Color'),
            ('GLOSSY', '_Metallic_Fake', 'Non-Color')
        ]

        if bpy.data.filepath:
            self._dir_path = os.path.dirname(bpy.data.filepath)
        else:
            self._dir_path = bpy.utils.user_resource('SCRIPTS')
            self.report({'WARNING'}, "Blend file not saved. Saving to user scripts folder.")

        if not os.path.exists(self._dir_path):
            os.makedirs(self._dir_path)

        self._queue = [('SETUP', None, None)] + maps_to_bake
        self._total_steps = len(self._queue)

        wm = context.window_manager
        wm.progress_begin(0, self._total_steps)
        window = context.window if context.window else wm.windows[0]
        self._timer = wm.event_timer_add(0.1, window=window)
        wm.modal_handler_add(self)

        return {'RUNNING_MODAL'}

    def generate_face_id_attribute(self, mesh):
        attr_name = "FaceIDColors"
        if attr_name in mesh.color_attributes:
            color_attr = mesh.color_attributes[attr_name]
        else:
            color_attr = mesh.color_attributes.new(
                name=attr_name,
                type='FLOAT_COLOR',
                domain='FACE'
            )

        num_faces = len(mesh.polygons)
        for i in range(num_faces):
            hue = (i * 0.618033988749895) % 1.0
            sat = 0.8 + (random.random() * 0.2)
            val = 0.8 + (random.random() * 0.2)
            r, g, b = colorsys.hsv_to_rgb(hue, sat, val)
            color_attr.data[i].color = (r, g, b, 1.0)

        return attr_name

    def modal(self, context, event):
        if event.type == 'ESC':
            self.cleanup(context, "Baking cancelled by user.", is_error=False)
            return {'CANCELLED'}

        if event.type == 'TIMER':
            if not self._queue:
                self.cleanup(context, "Baking Complete! Check the blend file folder.")
                return {'FINISHED'}

            try:
                task = self._queue.pop(0)
                self._current_step += 1

                wm = context.window_manager
                wm.progress_update(self._current_step)

                if task[0] == 'SETUP':
                    context.workspace.status_text_set(f"Bake Task ({self._current_step}/{self._total_steps}): Preparing UVs & Scene...")
                    self.setup_scene(context)
                else:
                    bake_type, suffix, color_space = task
                    context.workspace.status_text_set(f"Bake Task ({self._current_step}/{self._total_steps}): Baking {bake_type} Map...")
                    self.bake_single_map(context, bake_type, suffix, color_space)

                for area in context.screen.areas:
                    area.tag_redraw()

            except Exception as e:
                self.cleanup(context, f"Baking error: {str(e)}", is_error=True)
                return {'CANCELLED'}

        return {'PASS_THROUGH'}

    def setup_scene(self, context):
        if bpy.context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        bpy.ops.object.mode_set(mode='EDIT')
        bpy.ops.mesh.select_all(action='SELECT')
        try:
            bpy.ops.uv.pack_islands(margin=self._margin)
        except Exception:
            bpy.ops.uv.pack_islands()
        bpy.ops.object.mode_set(mode='OBJECT')

        if self.use_face_id_colors:
            self.generate_face_id_attribute(self._obj.data)

        context.scene.render.engine = 'CYCLES'
        context.scene.cycles.samples = self._samples

    def bake_single_map(self, context, bake_type, suffix, color_space):
        img_name = f"Baked_{bake_type}{suffix}"

        if img_name in bpy.data.images:
            bpy.data.images.remove(bpy.data.images[img_name])

        bake_image = bpy.data.images.new(img_name, self._img_size, self._img_size)
        try:
            bake_image.colorspace_settings.name = color_space
        except Exception:
            pass

        for mat in self._obj.data.materials:
            if mat and mat.use_nodes:
                nodes = mat.node_tree.nodes
                
                for node in list(nodes):
                    if node.type == 'TEX_IMAGE' and node.image and img_name in node.image.name:
                        nodes.remove(node)

                node = nodes.new('ShaderNodeTexImage')
                node.image = bake_image
                for n in nodes:
                    n.select = False
                node.select = True
                nodes.active = node

                if bake_type == 'DIFFUSE' and self.use_face_id_colors:
                    attr_node = nodes.new('ShaderNodeAttribute')
                    attr_node.attribute_name = "FaceIDColors"
                    
                    bsdf = next((n for n in nodes if n.type == 'BSDF_PRINCIPLED'), None)
                    if bsdf:
                        mat.node_tree.links.new(attr_node.outputs['Color'], bsdf.inputs['Base Color'])

        context.scene.cycles.bake_type = bake_type
        if bake_type == 'DIFFUSE':
            bpy.ops.object.bake(type='DIFFUSE', pass_filter={'COLOR'}, use_clear=True)
        else:
            bpy.ops.object.bake(type=bake_type, use_clear=True)

        full_path = os.path.join(self._dir_path, f"{img_name}.png")
        bake_image.filepath_raw = full_path
        bake_image.save()

    def cleanup(self, context, message, is_error=False):
        wm = context.window_manager
        if self._timer:
            wm.event_timer_remove(self._timer)
            self._timer = None
        wm.progress_end()
        context.workspace.status_text_set(None)
        
        report_type = 'WARNING' if is_error else 'INFO'
        self.report({report_type}, message)

def draw_menu_item(self, context):
    if context.active_object and context.active_object.type == 'MESH':
        self.layout.separator()
        
        op = self.layout.operator(OBJECT_OT_auto_bake_modal.bl_idname, text="Auto Bake All Maps", icon='RENDER_STILL')
        op.use_face_id_colors = False
        
        op_id = self.layout.operator(OBJECT_OT_auto_bake_modal.bl_idname, text="Auto Bake with Face ID Colors", icon='COLORSET_01_VEC')
        op_id.use_face_id_colors = True

classes = (
    AutoBakeAddonPreferences,
    OBJECT_OT_auto_bake_modal,
)

def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.VIEW3D_MT_object_context_menu.append(draw_menu_item)

def unregister():
    bpy.types.VIEW3D_MT_object_context_menu.remove(draw_menu_item)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)

if __name__ == "__main__":
    register()
