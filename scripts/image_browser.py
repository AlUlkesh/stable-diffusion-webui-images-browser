from PIL import Image, ImageOps, UnidentifiedImageError, ImageDraw
from datetime import datetime
from io import StringIO, BytesIO
from itertools import chain
from modules import paths, shared, script_callbacks, scripts, images
from modules.shared import opts, cmd_opts
from modules.ui_common import plaintext_to_html, save_files
from modules.ui_components import ToolButton, DropdownMulti
from packaging import version
from pathlib import Path
from typing import List, Tuple
import base64
import codecs
import csv
import gradio as gr
import hashlib
import importlib
import inspect
import json
import logging
import math
import modules.extras
import modules.images
import modules.ui
import os
import platform
import random
import re
import shutil
import stat
import subprocess as sp
import sys
import tempfile
import threading
import time
import torch
import traceback

try:
    from scripts.wib import wib_db
except ModuleNotFoundError:
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "scripts")))
    from wib import wib_db

try:
    from send2trash import send2trash
    send2trash_installed = True
except ImportError:
    print("Image Browser: send2trash is not installed. Recycle bin cannot be used.")
    send2trash_installed = False

try:
    import cv2
    opencv_installed = True
except ImportError:
    print("Image Browser: opencv is not installed. Video related actions cannot be performed.")
    opencv_installed = False

try:
    from modules import generation_parameters_copypaste as sendto
except ImportError:
    from modules import infotext_utils as sendto

try:
    from modules_forge import forge_version
    forge = True
except ImportError:
    forge = False

try:
    from modules.infotext_utils import register_paste_params_button, ParamBinding
except ImportError:
    pass

# Force reload wib_db, as it doesn't get reloaded otherwise, if an extension update is started from webui
importlib.reload(wib_db)

yappi_do = False
save_files_lock = threading.Lock()

components_list = ["Sort by", "Filename keyword search", "EXIF keyword search", "Ranking Filter", "Aesthestic Score", "Generation Info", "File Name", "File Time", "Open Folder", "Send to buttons", "Copy to directory", "Gallery Controls Bar", "Ranking Bar", "Delete Bar", "Additional Generation Info"]

num_of_imgs_per_page = 0
loads_files_num = 0
image_ext_list = [".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".svg", ".avif"]
video_ext_list = [".mp4", ".mov", ".avi", ".wmv", ".flv", ".mkv", ".webm", ".mpeg", ".mpg", ".3gp", ".ogv", ".m4v"]
if not opencv_installed:
    video_ext_list = []
exif_cache = {}
aes_cache = {}
none_select = "Nothing selected"
refresh_symbol = "\U0001f504"  # 🔄
up_symbol = "\U000025b2"  # ▲
down_symbol = "\U000025bc"  # ▼
caution_symbol = "\U000026a0"  # ⚠
folder_symbol = "\U0001f4c2"  # 📂
play_symbol = "\U000023f5"  # ⏵
current_depth = 0
init = True
copy_move = ["Move", "Copy"]
copied_moved = ["Moved", "Copied"]
np = "negative_prompt: "
openoutpaint = False
controlnet = False
js_dummy_return = None
log_file = os.path.join(scripts.basedir(), "image_browser.log")
optimized_cache = os.path.join(tempfile.gettempdir(),"optimized")
show_progress_setting = True
gradio_min = "3.23.0"
gradio3_new_gallery_syntax = "3.39.0"
gradio4 = "4.0.0"
gradio4_new_gallery_syntax = "4.16.0"
temp_temp = os.path.join(scripts.basedir(), "temp")

db_version = wib_db.check()

favorite_tab_name = "Favorites"
default_tab_options = ["txt2img", "img2img", "txt2img-grids", "img2img-grids", "Extras", favorite_tab_name, "Others", "All", "Maintenance"]

def check_image_browser_active_tabs():
    last_default_tab = wib_db.get_last_default_tab()
    if last_default_tab[0] == "Others":
        # New tabs don't exist yet in image_browser_active_tabs, add them
        with wib_db.transaction() as cursor:
            wib_db.update_db_data(cursor, "last_default_tab", "Maintenance")
        
        if hasattr(opts, "image_browser_active_tabs"):
            active_and_new_tabs = f"{opts.image_browser_active_tabs}, All, Maintenance"
            shared.opts.__setattr__("image_browser_active_tabs", active_and_new_tabs)
            shared.opts.save(shared.config_filename)

check_image_browser_active_tabs()
tabs_list = [tab.strip() for tab in chain.from_iterable(csv.reader(StringIO(opts.image_browser_active_tabs))) if tab] if hasattr(opts, "image_browser_active_tabs") and opts.image_browser_active_tabs != ""  else default_tab_options

path_maps = {
    "txt2img": opts.outdir_samples or opts.outdir_txt2img_samples,
    "img2img": opts.outdir_samples or opts.outdir_img2img_samples,
    "txt2img-grids": opts.outdir_grids or opts.outdir_txt2img_grids,
    "img2img-grids": opts.outdir_grids or opts.outdir_img2img_grids,
    "Extras": opts.outdir_samples or opts.outdir_extras_samples,
    favorite_tab_name: opts.outdir_save
}

class ImageBrowserTab():

    seen_base_tags = set()

    def __init__(self, name: str):
        self.name: str = os.path.basename(name) if os.path.isdir(name) else name
        self.path: str = os.path.realpath(path_maps.get(name, name))
        self.base_tag: str = f"image_browser_tab_{self.get_unique_base_tag(self.remove_invalid_html_tag_chars(self.name).lower())}"

    def remove_invalid_html_tag_chars(self, tag: str) -> str:
        # Removes any character that is not a letter, a digit, a hyphen, or an underscore
        removed = re.sub(r"[^a-zA-Z0-9\-_]", "", tag)
        return removed

    def get_unique_base_tag(self, base_tag: str) -> str:
        counter = 1
        while base_tag in self.seen_base_tags:
            match = re.search(r"_(\d+)$", base_tag)
            if match:
                counter = int(match.group(1)) + 1
                base_tag = re.sub(r"_(\d+)$", f"_{counter}", base_tag)
            else:
                base_tag = f"{base_tag}_{counter}"
            counter += 1
        self.seen_base_tags.add(base_tag)
        return base_tag

    def __str__(self):
        return f"Name: {self.name} / Path: {self.path} / Base tag: {self.base_tag} / Seen base tags: {self.seen_base_tags}"

tabs_list = [ImageBrowserTab(tab) for tab in tabs_list]

# Set temp_dir from webui settings, so gradio uses it
if shared.opts.temp_dir != "":
    tempfile.tempdir = shared.opts.temp_dir
    if forge:
        # Workaround for forge: Its ui_tempdir seems to not use the temp_dir configuration
        # The following makes sure, that onchange triggers after setting temp_dir
        shared.opts.temp_dir = temp_temp
        shared.opts.temp_dir = tempfile.tempdir

debug_level_types = ["none", "warning log", "debug log", "javascript log", "capture logs to file"]

debug_levels_list = []
for i in range(len(debug_level_types)):
    level = debug_level_types[i].split(" ")[0]
    text = str(i) + " - " + debug_level_types[i]
    debug_levels_list.append((level, text))

def debug_levels(arg_value=None, arg_level=None, arg_text=None):
    if arg_value is not None:
        return arg_value, debug_levels_list[arg_value]
    elif arg_level is not None:
        for i, (level, text) in enumerate(debug_levels_list):
            if level == arg_level:
                return i, debug_levels_list[i]
    elif arg_text is not None:
        for i, (level, text) in enumerate(debug_levels_list):
            if text == arg_text:
                return i, debug_levels_list[i]

# Logging
logger = None
logger_mode = None

def setup_file_handler():
    handler_active = False
    handlers = logger.handlers
    for handler in handlers:
        if isinstance(handler, logging.FileHandler):
            if os.path.basename(handler.baseFilename) == os.path.basename(log_file):
                handler_active = True
                break
    if not handler_active:
        file_handler = logging.FileHandler(log_file)
        file_handler.setLevel(logger_mode)
        formatter = logging.Formatter(f"%(asctime)s image_browser.py: %(message)s", datefmt="%Y-%m-%d-%H:%M:%S")
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

def setup_debug():
    global logger, logger_mode
    try:
        common_logger = True
        logger = shared.log
    except AttributeError:
        common_logger = False
        logger = logging.getLogger(__name__)
    logger.disabled = False
    logger_mode = logging.ERROR
    level_value = 0
    capture_level_value = 99
    if hasattr(opts, "image_browser_debug_level"):
        warning_level_value, (warning_level, warning_level_text) = debug_levels(arg_level="warning")
        debug_level_value, (debug_level, debug_level_text) = debug_levels(arg_level="debug")
        capture_level_value, (capture_level, capture_level_text) = debug_levels(arg_level="capture")
        level_value, (level, level_text) = debug_levels(arg_text=opts.image_browser_debug_level)
        if level_value >= debug_level_value:
            logger_mode = logging.DEBUG
        elif level_value >= warning_level_value:
            logger_mode = logging.WARNING
    logger.setLevel(logger_mode)
    if not common_logger:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logger_mode)
        formatter = logging.Formatter(f"%(asctime)s image_browser.py: %(message)s", datefmt="%Y-%m-%d-%H:%M:%S")
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
    if level_value >= capture_level_value:
        try:
            os.unlink(log_file)
        except FileNotFoundError:
            pass
        setup_file_handler()
    logger.warning(f"debug_level: {level_value}")
    # Debug logging
    if logger.getEffectiveLevel() == logging.DEBUG:
        logger.debug(f"{sys.executable} {sys.version}")
        logger.debug(f"{platform.system()} {platform.version()}")
        try:
            git = os.environ.get("GIT", "git")
            webui_commit_hash = os.popen(f"{git} rev-parse HEAD").read().strip()
            sm_hashes = os.popen(f"{git} submodule").read()
            sm_hashes_lines = sm_hashes.splitlines()
            image_browser_commit_hash = f"image_browser_commit_hash not found: {sm_hashes}"
            for sm_hashes_line in sm_hashes_lines:
                if "images-browser" in sm_hashes_line.lower():
                    image_browser_commit_hash = sm_hashes_line[1:41]
                    break            
        except Exception as e:
            webui_commit_hash = e
            image_browser_commit_hash = e
        logger.debug(f"Webui {webui_commit_hash}")
        logger.debug(f"Image Browser {image_browser_commit_hash}")
        logger.debug(f"Gradio {gr.__version__}")
        logger.debug(f"{paths.script_path}")
        with open(cmd_opts.ui_config_file, "r", encoding="utf-8") as f:
            logger.debug(f.read())
        with open(cmd_opts.ui_settings_file, "r", encoding="utf-8") as f:
            logger.debug(f.read())
        logger.debug(os.path.realpath(__file__))
        logger.debug([str(tab) for tab in tabs_list])
        logger.debug(f"db_version: {db_version}")

setup_debug()

def delete_recycle(filename):
    if opts.image_browser_delete_recycle and send2trash_installed:
        send2trash(filename)
    else:
        file = Path(filename)
        file.unlink()
    return

def img_path_subdirs_get(img_path):
    subdirs = []
    subdirs.append(none_select)
    for item in os.listdir(img_path):
        item_path = os.path.join(img_path, item)
        if os.path.isdir(item_path):
            subdirs.append(item_path)
    return gr.update(choices=subdirs)

def img_path_add_remove(img_dir, path_recorder, add_remove, img_path_depth):
    img_dir = os.path.realpath(img_dir)    
    if add_remove == "add" or (add_remove == "remove" and img_dir in path_recorder):
        if add_remove == "add":
            path_recorder[img_dir] = {
                "depth": int(img_path_depth),
                "path_display": f"{img_dir} [{int(img_path_depth)}]"
            }
            wib_db.update_path_recorder(img_dir, path_recorder[img_dir]["depth"], path_recorder[img_dir]["path_display"])
        else:
            del path_recorder[img_dir]
            wib_db.delete_path_recorder(img_dir)
    path_recorder_formatted = [value.get("path_display") for key, value in path_recorder.items()]
    path_recorder_formatted = sorted(path_recorder_formatted, key=lambda x: natural_keys(x.lower()))

    if add_remove == "remove":
        selected = next(iter(path_recorder.values()))["path_display"] if path_recorder else None
    else:
        selected = path_recorder[img_dir]["path_display"]
    return path_recorder, gr.update(choices=path_recorder_formatted, value=selected)

def sort_order_flip(turn_page_switch, sort_order):
    if sort_order == up_symbol:
        sort_order = down_symbol
    else:
        sort_order = up_symbol
    return 1, turn_page_switch + 1, sort_order

def read_path_recorder():
    path_recorder = wib_db.load_path_recorder()
    path_recorder_formatted = [value.get("path_display") for key, value in path_recorder.items()]
    path_recorder_formatted = sorted(path_recorder_formatted, key=lambda x: natural_keys(x.lower()))
    path_recorder_unformatted = list(path_recorder.keys())
    path_recorder_unformatted = sorted(path_recorder_unformatted, key=lambda x: natural_keys(x.lower()))

    return path_recorder, path_recorder_formatted, path_recorder_unformatted

def pure_path(path):
    if path == []:
        return path, 0
    if not isinstance(path, str):
        return "", 0
    match = re.search(r" \[(\d+)\]$", path)
    if match:
        path = path[:match.start()]
        depth = int(match.group(1))
    else:
        depth = 0
    path = os.path.realpath(path)
    return path, depth

def browser2path(img_path_browser):
    img_path, _ = pure_path(img_path_browser)
    return img_path

def totxt(file):
    base, _ = os.path.splitext(file)
    file_txt = base + ".txt"

    return file_txt

def tab_select():
    path_recorder, path_recorder_formatted, path_recorder_unformatted = read_path_recorder()
    return path_recorder, gr.update(choices=path_recorder_unformatted)

def js_logs_output(js_log):
    logger.debug(f"js_log: {js_log}")
    return js_log

def ranking_filter_settings(page_index, turn_page_switch, ranking_filter):
    if ranking_filter == "Min-max":
        interactive = True
    else:
        interactive = False
    page_index = 1
    return page_index, turn_page_switch + 1, gr.update(interactive=interactive), gr.update(interactive=interactive)

def forget_files(filenames):
    # A new file can get the same path, it must not inherit thumbnail, exif data and ranking
    try:
        wib_db.delete_files(filenames)
    except Exception as e:
        logger.warning(f"Failed to delete files from database: {e}")
    for filename in filenames:
        exif_cache.pop(filename, None)
        aes_cache.pop(filename, None)
        for cache_path in hash_image_path(filename):
            try:
                if os.path.exists(cache_path):
                    os.remove(cache_path)
            except OSError as e:
                logger.warning(f"Failed to delete thumbnail: {e}")

def copy_file(src, dst):
    try:
        shutil.copyfile(src, dst)
    except shutil.SameFileError:
        raise
    except Exception:
        # Don't leave an incomplete copy
        remove_files([dst])
        raise
    try:
        shutil.copystat(src, dst)
    except OSError as e:
        # Some network drives refuse date and permissions, the copy itself is complete
        logger.warning(f"Failed to copy date and permissions: {e}")

def remove_files(filenames):
    for filename in filenames:
        try:
            if os.path.exists(filename):
                os.remove(filename)
        except OSError as e:
            logger.warning(f"Failed to remove file: {e}")

def reduplicative_file_move(src, dst):
    def same_name_file(basename, path):
        name, ext = os.path.splitext(basename)
        f_list = os.listdir(path)
        max_num = 0
        for f in f_list:
            if len(f) <= len(basename):
                continue
            f_ext = f[-len(ext):] if len(ext) > 0 else ""
            if f[:len(name)] == name and f_ext == ext:                
                if f[len(name)] == "(" and f[-len(ext)-1] == ")":
                    number = f[len(name)+1:-len(ext)-1]
                    if number.isdigit():
                        if int(number) > max_num:
                            max_num = int(number)
        while is_taken(os.path.join(path, f"{name}({max_num + 1}){ext}")):
            max_num += 1
        return f"{name}({max_num + 1}){ext}"
    def is_taken(path):
        return os.path.exists(path) or (src_txt_exists and os.path.exists(totxt(path)))
    os.makedirs(dst, exist_ok=True)
    name = os.path.basename(src)
    save_name = os.path.join(dst, name)
    src_txt_exists = False
    if opts.image_browser_txt_files:
        src_txt = totxt(src)
        if os.path.exists(src_txt):
            src_txt_exists = True
    if is_taken(save_name):
        save_name = os.path.join(dst, same_name_file(name, dst))
    if opts.image_browser_copy_image:
        copy_file(src, save_name)
    else:
        shutil.move(src, save_name, copy_file)
    if src_txt_exists:
        try:
            if opts.image_browser_copy_image:
                copy_file(src_txt, totxt(save_name))
            else:
                shutil.move(src_txt, totxt(save_name), copy_file)
        except Exception as e:
            # Must not raise, the file has already been moved or copied
            logger.warning(f"Failed to handle txt file: {e}")
    return save_name

def move_ranking(src, dst):
    # Must not raise, the file has already been moved or copied
    try:
        # Same notation as in the gallery
        dst = os.path.join(os.path.realpath(os.path.dirname(dst)), os.path.basename(dst))
        wib_db.update_ranking(dst, wib_db.select_ranking(src))
        if not os.path.exists(src):
            forget_files([src])
    except Exception as e:
        logger.warning(f"Failed to move or copy ranking: {e}")

def list_files(path):
    # Subdirectories can be links, also to a directory that has already been read
    filenames = set()
    read_dirs = set()
    for root, dirs, files in os.walk(path, followlinks=True):
        root = os.path.realpath(root)
        if root in read_dirs:
            dirs.clear()
        else:
            read_dirs.add(root)
            filenames.update(os.path.join(root, file) for file in files)
    return filenames

def rename_in_log(path, old_name, new_name):
    # save_files has just added a row with the old name at the end of its log.csv
    try:
        with open(os.path.join(path, "log.csv"), "r+b") as file:
            log = file.read()
            position = log.rfind(old_name.encode("utf8"))
            if position >= 0:
                file.seek(position)
                file.write(new_name.encode("utf8") + log[position + len(old_name.encode("utf8")):])
                file.truncate()
    except Exception as e:
        logger.warning(f"Failed to update log.csv: {e}")

def is_save_files_expects_tuple():
    result = True
    try:
        src = inspect.getsource(save_files)
        if "image_from_url_text" in src:
            result = False
    except Exception:
        pass
    return result

def save_image(file_name, filenames, page_index, turn_page_switch, dest_path):
    if file_name is not None and os.path.exists(file_name):
        try:
            # Check if txt file exists and should be handled
            src_txt_exists = False
            src_txt = None
            if opts.image_browser_txt_files:
                src_txt = totxt(file_name)
                if os.path.exists(src_txt):
                    src_txt_exists = True
            
            # Use the existing save_files function from ui_common.py
            # First, we need to prepare the data in the format expected by save_files
            
            # Read image metadata
            image = None
            try:
                image = Image.open(file_name)
                geninfo, items = images.read_info_from_image(image)
                
                # Parse generation parameters if available
                if geninfo:
                    # Use the already imported sendto module for parameter parsing
                    parameters = sendto.parse_generation_parameters(geninfo, [])
                else:
                    parameters = {}
                
                # Create data structure expected by save_files
                js_data = {
                    "infotexts": [geninfo or ""],
                    "index_of_first_image": 0,
                    "width": image.width,
                    "height": image.height,
                    "sampler_name": parameters.get("Sampler", "Unknown"),
                    "cfg_scale": parameters.get("CFG scale", 7.0),
                    "steps": parameters.get("Steps", 20),
                    "sd_model_name": parameters.get("Model", "Unknown"),
                    "sd_model_hash": parameters.get("Model hash", "Unknown")
                }
                
                # Prepare image data as expected by different save_files forks
                if is_save_files_expects_tuple():
                    images_data = [(image, None)]
                else:
                    with BytesIO() as buf:
                        image.save(buf, format="PNG", optimize=True)
                        encoded = base64.b64encode(buf.getbuffer()).decode("ascii")

                    images_data = [encoded]

                # Other saves must wait, they would use our destination
                with save_files_lock:
                    if not os.path.exists(file_name):
                        # Moved by another save in the meantime
                        image.close()
                        return "<div style='color:#999'>Image not found (may have been already moved)</div>", filenames, page_index, turn_page_switch

                    # Temporarily change the output directory to our destination
                    original_outdir = shared.opts.outdir_save
                    shared.opts.outdir_save = dest_path
                    original_replace_action = None
                    original_save_txt = False
                    files_before = None
                    own_files = []
                    
                    try:
                        # Without a number in the filename, save_files could replace a file with the same name
                        if not shared.opts.save_images_add_number:
                            files_before = list_files(dest_path)
                            if hasattr(shared.opts, "save_images_replace_action"):
                                original_replace_action = shared.opts.save_images_replace_action
                                shared.opts.save_images_replace_action = "Add number suffix"
                            # The .txt file of save_files could replace the one of another image, it is written below
                            if shared.opts.save_txt:
                                shared.opts.save_txt = False
                                original_save_txt = True

                        # Call the existing save_files function
                        file_result, message_result = save_files(
                            json.dumps(js_data),
                            images_data,
                            False,  # do_make_zip
                            0       # index
                        )
                        message = message_result

                        # Get the saved image filename from the result
                        saved_image_path = None
                        if file_result and "value" in file_result and file_result["value"]:
                            saved_files = file_result["value"] if isinstance(file_result["value"], list) else [file_result["value"]]
                            # Find the image file (not zip)
                            for saved_file in saved_files:
                                if isinstance(saved_file, str) and not saved_file.endswith(".zip"):
                                    saved_image_path = os.path.normpath(saved_file)
                                    break

                        if saved_image_path:
                            logged_name = os.path.relpath(saved_image_path, dest_path)

                        if saved_image_path and files_before is not None:
                            saved_dir, saved_name = os.path.split(saved_image_path)
                            real_dir = os.path.realpath(saved_dir)
                            new_names = [os.path.basename(f) for f in list_files(dest_path) - files_before if os.path.dirname(f) == real_dir]
                            if saved_name not in new_names:
                                # A1111 returns the filename without the suffix it has added
                                base, ext = os.path.splitext(saved_name)
                                saved_name = next((f for f in new_names if f.startswith(f"{base}-") and f.endswith(ext)), None)
                                saved_image_path = os.path.join(saved_dir, saved_name) if saved_name else None
                                if saved_image_path:
                                    message = plaintext_to_html(f"Saved: {os.path.relpath(saved_image_path, dest_path)}")

                        if not saved_image_path:
                            raise FileNotFoundError("saved image not found")

                        # save_files writes the image again and loses animation, other metadata and quality: put the original file in its place
                        base, ext = os.path.splitext(saved_image_path)
                        src_ext = os.path.splitext(file_name)[1]
                        if src_ext.lower() == ext.lower():
                            src_ext = ext
                        own_files = [saved_image_path] + [os.path.normpath(f) for f in saved_files if str(f).endswith(".txt")]
                        def is_taken(path):
                            return path not in own_files and os.path.exists(path)
                        dest_image_path = base + src_ext
                        number = 0
                        while is_taken(dest_image_path) or ((src_txt_exists or original_save_txt) and is_taken(totxt(dest_image_path))):
                            number += 1
                            dest_image_path = f"{base}-{number}{src_ext}"
                        own_files.append(dest_image_path)
                        copy_file(file_name, dest_image_path)
                        if dest_image_path != saved_image_path:
                            os.remove(saved_image_path)
                            message = plaintext_to_html(f"Saved: {os.path.relpath(dest_image_path, dest_path)}")

                        dest_name = os.path.relpath(dest_image_path, dest_path)
                        if dest_name != logged_name and getattr(shared.opts, "save_write_log_csv", True):
                            rename_in_log(dest_path, logged_name, dest_name)

                        # Handle .txt file copying/moving manually since save_files doesn't know about it
                        if src_txt_exists or original_save_txt:
                            # Calculate destination txt file path
                            dest_txt = totxt(dest_image_path)
                            try:
                                if src_txt_exists:
                                    copy_file(src_txt, dest_txt)
                                else:
                                    with open(dest_txt, "w", encoding="utf8") as file:
                                        file.write(f"{geninfo}\n")
                            except Exception as e:
                                # Without a complete copy the original must stay
                                src_txt_exists = False
                                logger.warning(f"Failed to handle txt file: {e}")
                
                    except Exception:
                        # The original image is still in its place, don't leave a second one
                        remove_files([f for f in own_files if os.path.realpath(f) != os.path.realpath(file_name)])
                        raise

                    finally:
                        # Restore original output directory
                        shared.opts.outdir_save = original_outdir
                        if original_replace_action is not None:
                            shared.opts.save_images_replace_action = original_replace_action
                        if original_save_txt:
                            shared.opts.save_txt = True
                
                    # Windows can't move or remove a file that is still open
                    image.close()

                    # If we're moving (not copying), remove the original file
                    if not opts.image_browser_copy_image:
                        try:
                            os.remove(file_name)
                            # txt file has been copied above
                            if src_txt_exists and os.path.exists(src_txt):
                                os.remove(src_txt)
                        except Exception as e:
                            logger.warning(f"Failed to remove original file: {e}")

                if not opts.image_browser_copy_image:
                    # Force page refresh with checking filenames
                    filenames = []
                    turn_page_switch += 1
                
            except Exception as e:
                logger.warning(f"Failed to use save_files function, falling back to reduplicative_file_move: {e}")
                if image is not None:
                    image.close()
                # Fallback to original method
                dest_image_path = reduplicative_file_move(file_name, dest_path)
                message = f"<div style='color:#999'>{copied_moved[opts.image_browser_copy_image]} to {dest_path}</div>"
                if not opts.image_browser_copy_image:
                    filenames = []
                    turn_page_switch += 1
                    
            move_ranking(file_name, dest_image_path)

        except Exception as e:
            logger.error(f"Error in save_image: {e}")
            message = "<div style='color:red'>Error occurred during save operation</div>"
    else:
        message = "<div style='color:#999'>Image not found (may have been already moved)</div>"

    return message, filenames, page_index, turn_page_switch

def delete_image(tab_base_tag_box, delete_num, name, filenames, image_index, visible_num, delete_confirm, turn_page_switch, image_page_list):
    logger.debug("delete_image")
    refresh = False
    delete_num = int(delete_num)
    image_index = int(image_index)
    visible_num = int(visible_num)
    image_page_list = json.loads(image_page_list)
    new_file_list = []
    new_image_page_list = []
    if name == "":
        refresh = True
    else:
        try:
            index_files = list(filenames).index(name)
            
            index_on_page = image_page_list.index(name)
        except ValueError as e:
            print(traceback.format_exc(), file=sys.stderr)
            # Something went wrong, force a page refresh
            refresh = True
    if not refresh:
        if not delete_confirm:
            delete_num = min(visible_num - index_on_page, delete_num)
        delete_num = min(len(filenames) - index_files, delete_num)
        new_file_list = filenames[:index_files] + filenames[index_files + delete_num:]
        new_image_page_list = image_page_list[:index_on_page] + image_page_list[index_on_page + delete_num:]

        deleted_files = []
        for i in range(index_files, index_files + delete_num):
            if os.path.exists(filenames[i]):
                if opts.image_browser_delete_message:
                    print(f"Deleting file {filenames[i]}")
                try:
                    delete_recycle(filenames[i])
                    deleted_files.append(filenames[i])
                    if opts.image_browser_txt_files:
                        txt_file = totxt(filenames[i])
                        if os.path.exists(txt_file):
                            delete_recycle(txt_file)
                except OSError as e:
                    print(f"Failed to delete file {filenames[i]}: {e}")
                    # The file is still there, show it again
                    refresh = True
            else:
                print(f"File does not exist {filenames[i]}")
                # If we reach this point (which we shouldn't), things are messed up, better force a page refresh
                refresh = True

        forget_files(deleted_files)

        # Off-screen images don't count
        visible_num = len(new_image_page_list)

    if refresh:
        turn_page_switch += 1
        select_image = False
    else:
        select_image = True

    return new_file_list, 1, turn_page_switch, visible_num, get_gallery_thumbnails(new_image_page_list), select_image, json.dumps(new_image_page_list)

def traverse_all_files(curr_path, image_list, tab_base_tag_box, img_path_depth) -> List[Tuple[str, os.stat_result, str, int]]:
    global current_depth
    logger.debug(f"curr_path: {curr_path}")
    if curr_path == "":
        return image_list
    f_list = [(os.path.join(curr_path, entry.name), entry.stat()) for entry in os.scandir(curr_path)]
    for f_info in f_list:
        fname, fstat = f_info
        if os.path.splitext(fname)[1].lower() in image_ext_list or os.path.splitext(fname)[1].lower() in video_ext_list:
            image_list.append(f_info)
        elif stat.S_ISDIR(fstat.st_mode):
            if (opts.image_browser_with_subdirs and tab_base_tag_box != "image_browser_tab_others") or (tab_base_tag_box == "image_browser_tab_all") or (tab_base_tag_box == "image_browser_tab_others" and img_path_depth != 0 and (current_depth < img_path_depth or img_path_depth < 0)):
                current_depth = current_depth + 1
                image_list = traverse_all_files(fname, image_list, tab_base_tag_box, img_path_depth)
                current_depth = current_depth - 1
    return image_list

def cache_exif(fileinfos):
    global exif_cache, aes_cache

    if yappi_do:
        import yappi
        import pandas as pd
        yappi.set_clock_type("wall")
        yappi.start()
    
    cache_exif_start = time.time()
    new_exif = 0
    new_aes = 0
    with wib_db.transaction() as cursor:
        for fi_info in fileinfos:
            found_exif = False
            found_aes = False
            if fi_info[0] in exif_cache:
                found_exif = True
            if fi_info[0] in aes_cache:
                found_aes = True
            is_img = os.path.splitext(fi_info[0])[1].lower() in image_ext_list
            if not found_exif or not found_aes or not is_img:
                exif_cache[fi_info[0]] = "0"
                aes_cache[fi_info[0]] = "0"
                if not is_img:
                    allExif = False
                else:
                    try:
                        image = Image.open(fi_info[0])
                        (_, allExif, allExif_html) = modules.extras.run_pnginfo(image)
                        image.close()
                    except SyntaxError:
                        allExif = False
                        logger.warning(f"Extension and content don't match: {fi_info[0]}")
                    except UnidentifiedImageError as e:
                        allExif = False
                        logger.warning(f"UnidentifiedImageError: {e}")
                    except Image.DecompressionBombError as e:
                        allExif = False
                        logger.warning(f"DecompressionBombError: {e}: {fi_info[0]}")
                    except PermissionError as e:
                        allExif = False
                        logger.warning(f"PermissionError: {e}: {fi_info[0]}")
                    except FileNotFoundError as e:
                        allExif = False
                        logger.warning(f"FileNotFoundError: {e}: {fi_info[0]}")
                    except OSError as e:
                        if e.errno == 22:
                            logger.warning(f"Caught OSError with error code 22: {fi_info[0]}")
                        else:
                            raise
                if allExif:
                    exif_cache[fi_info[0]] = allExif
                    wib_db.update_exif_data(cursor, fi_info[0], allExif)
                    new_exif = new_exif + 1

                    m = re.search("(?:aesthetic_score:|Score:) (\d+.\d+)", allExif, flags=re.IGNORECASE)
                    if m:
                        aes_value = m.group(1)
                    else:
                        aes_value = "0"
                    aes_cache[fi_info[0]] = aes_value
                    wib_db.update_exif_data_by_key(cursor, fi_info[0], "aesthetic_score", aes_value)
                    new_aes = new_aes + 1
                else:
                    try:
                        filename = os.path.splitext(fi_info[0])[0] + ".txt"
                        geninfo = ""
                        with open(filename) as f:
                            for line in f:
                                geninfo += line
                        exif_cache[fi_info[0]] = geninfo
                        wib_db.update_exif_data_by_key(cursor, fi_info[0], geninfo)
                        new_exif = new_exif + 1

                        m = re.search("(?:aesthetic_score:|Score:) (\d+.\d+)", geninfo, flags=re.IGNORECASE)
                        if m:
                            aes_value = m.group(1)
                        else:
                            aes_value = "0"
                        aes_cache[fi_info[0]] = aes_value
                        wib_db.update_exif_data_by_key(cursor, fi_info[0], "aesthetic_score", aes_value)
                        new_aes = new_aes + 1
                    except Exception:
                        if is_img:
                            logger.warning(f"cache_exif: No EXIF in image or txt file for {fi_info[0]}")
                        # Saved with defaults to not scan it again next time
                        exif_cache[fi_info[0]] = "0"
                        allExif = "0"
                        wib_db.update_exif_data(cursor, fi_info[0], allExif)
                        new_exif = new_exif + 1

                        aes_value = "0"
                        aes_cache[fi_info[0]] = aes_value
                        wib_db.update_exif_data_by_key(cursor, fi_info[0], "aesthetic_score", aes_value)
                        new_aes = new_aes + 1

    if yappi_do:
        yappi.stop()
        pd.set_option("display.float_format", lambda x: "%.6f" % x)
        yappi_stats = yappi.get_func_stats().strip_dirs()
        data = [(s.name, s.ncall, s.tsub, s.ttot, s.ttot/s.ncall) for s in yappi_stats]
        df = pd.DataFrame(data, columns=["name", "ncall", "tsub", "ttot", "tavg"])
        print(df.to_string(index=False))
        yappi.get_thread_stats().print_all()

    cache_exif_end = time.time()
    logger.debug(f"cache_exif: {new_exif}/{len(fileinfos)} cache_aes: {new_aes}/{len(fileinfos)} {round(cache_exif_end - cache_exif_start, 1)} seconds")

def exif_rebuild(maint_wait):
    global exif_cache, aes_cache
    if opts.image_browser_scan_exif:
        logger.debug("Rebuild start")
        exif_dirs = wib_db.get_exif_dirs()
        exif_cache = {}
        aes_cache = {}
        for key, value in exif_dirs.items():
            if os.path.exists(key):
                print(f"Rebuilding {key}")
                fileinfos = traverse_all_files(key, [], "", 0)
                cache_exif(fileinfos)
        logger.debug("Rebuild end")
        maint_last_msg = "Rebuild finished"
    else:
        maint_last_msg = "Exif cache not enabled in settings"

    return maint_wait, maint_last_msg

def exif_delete_0(maint_wait):
    global exif_cache, aes_cache
    if opts.image_browser_scan_exif:
        with wib_db.transaction() as cursor:
            wib_db.delete_exif_0(cursor)
        exif_cache = wib_db.load_exif_data(exif_cache)
        aes_cache = wib_db.load_aes_data(aes_cache)
        maint_last_msg = "Delete finished"
    else:
        maint_last_msg = "Exif cache not enabled in settings"

    return maint_wait, maint_last_msg

def exif_update_dirs(maint_update_dirs_path_recorder, maint_update_dirs_exif_data, maint_update_dirs_ranking, maint_update_dirs_from, maint_update_dirs_to, maint_wait):
    global exif_cache, aes_cache
    if maint_update_dirs_from == "":
        maint_last_msg = "From is empty"
    elif maint_update_dirs_to == "":
        maint_last_msg = "To is empty"
    else:
        maint_update_dirs_from = os.path.realpath(maint_update_dirs_from)
        maint_update_dirs_to = os.path.realpath(maint_update_dirs_to)
        rows = 0
        with wib_db.transaction() as cursor:
            if maint_update_dirs_path_recorder:
                wib_db.update_path_recorder_mult(cursor, maint_update_dirs_from, maint_update_dirs_to)
                rows = rows + cursor.rowcount
            if maint_update_dirs_exif_data:
                wib_db.update_exif_data_mult(cursor, maint_update_dirs_from, maint_update_dirs_to)
                rows = rows + cursor.rowcount
            if maint_update_dirs_ranking:
                wib_db.update_ranking_mult(cursor, maint_update_dirs_from, maint_update_dirs_to)
                rows = rows + cursor.rowcount
        if rows == 0:
            maint_last_msg = "No rows updated"
        else:
            maint_last_msg = f"{rows} rows updated. Please reload UI!"

    return maint_wait, maint_last_msg

def recreate_hash(maint_wait):
    version = str(db_version)
    with wib_db.transaction() as cursor:
        wib_db.migrate_filehash(cursor, version)
    maint_last_msg = "Hashes recreated"

    return maint_wait, maint_last_msg

def reapply_ranking(path_recorder, maint_wait):
    dirs = {}

    for tab in tabs_list:
        if os.path.exists(tab.path):
            dirs[tab.path] = tab.path

    for key in path_recorder:
        if os.path.exists(key):
            dirs[key] = key

    with wib_db.transaction() as cursor:
        # Traverse all known dirs, check if missing rankings are due to moved files
        for key in dirs.keys():
            fileinfos = traverse_all_files(key, [], "", 0)
            for (file, _) in fileinfos:
                # Is there a ranking for this full filepath
                ranking_by_file = wib_db.get_ranking_by_file(cursor, file)
                if ranking_by_file is None:
                    name = os.path.basename(file)
                    (ranking_by_name, alternate_hash) = wib_db.get_ranking_by_name(cursor, name)
                    # Is there a ranking only for the filename
                    if ranking_by_name is not None:
                        hash = wib_db.get_hash(file)
                        (alternate_file, alternate_ranking) = ranking_by_name
                        if alternate_ranking is not None and alternate_hash is not None:
                            (alternate_hash,) = alternate_hash
                        # Does the found filename's file have no hash or the same hash?
                        if alternate_hash is None or hash == alternate_hash:
                            if os.path.exists(alternate_file):
                                # Insert ranking as a copy of the found filename's ranking
                                wib_db.insert_ranking(cursor, file, alternate_ranking, hash)
                            else:
                                # Replace ranking of the found filename
                                wib_db.replace_ranking(cursor, file, alternate_file, hash)

    maint_last_msg = "Rankings reapplied"

    return maint_wait, maint_last_msg

def restart_debug(maint_wait):
    setup_file_handler()
    maint_last_msg = "Debug restarted"

    return maint_wait, maint_last_msg

def atof(text):
    try:
        retval = float(text)
    except ValueError:
        retval = text
    return retval

def natural_keys(text):
    '''
    alist.sort(key=natural_keys) sorts in human order
    http://nedbatchelder.com/blog/200712/human_sorting.html
    (See Toothy's implementation in the comments)
    float regex comes from https://stackoverflow.com/a/12643073/190597
    '''
    return [ atof(c) for c in re.split(r"[+-]?([0-9]+(?:[.][0-9]*)?|[.][0-9]+)", text) ]

def open_folder(path):
    if os.path.exists(path):
        # Code from ui_common.py
        if not shared.cmd_opts.hide_ui_dir_config:
            if platform.system() == "Windows":
                os.startfile(path)
            elif platform.system() == "Darwin":
                sp.Popen(["open", path])
            elif "microsoft-standard-WSL2" in platform.uname().release:
                sp.Popen(["wsl-open", path])
            else:
                sp.Popen(["xdg-open", path])

def check_ext(ext):
    found = False
    scripts_list = scripts.list_scripts("scripts", ".py")
    for scriptfile in scripts_list:
            if ext in scriptfile.basedir.lower():
                found = True
                break
    return found

def exif_search(needle, haystack, use_regex):
    # Convert both haystack and needle to lowercase for case-insensitive search
    haystack = haystack.lower()
    needle = needle.lower()
    
    if use_regex:
        # Set regex flags for dotall (dot matches newline) and ignore case
        flags = re.DOTALL | re.IGNORECASE
        pattern = re.compile(needle, flags)
        return pattern.search(haystack) is not None
    else:
        # Function to parse and evaluate the logical expression
        def parse_expression(expression):
            # Split the expression by 'or' to handle OR logic first
            or_parts = expression.split(" or ")
            for part in or_parts:
                # Split each part by 'and' to handle AND logic
                and_parts = part.split(" and ")
                # Check if all conditions in the AND part are satisfied
                if all(
                    (subpart[4:] not in haystack) if subpart.startswith("not ") 
                    else (subpart in haystack) 
                    for subpart in and_parts
                ):
                    return True
            # Return False if none of the OR parts evaluate to True
            return False
        
        return parse_expression(needle)

def get_all_images(dir_name, sort_by, sort_order, keyword, tab_base_tag_box, img_path_depth, ranking_filter, ranking_filter_min, ranking_filter_max, aes_filter_min, aes_filter_max, exif_keyword, negative_prompt_search, use_regex):
    global current_depth
    logger.debug("get_all_images")
    current_depth = 0
    fileinfos = []
    if tab_base_tag_box == "image_browser_tab_all":
        for path in path_maps.values():
            list1 = fileinfos
            list2 = traverse_all_files(os.path.realpath(path), [], tab_base_tag_box, img_path_depth)
            tmp = dict(list1)
            tmp.update(dict(list2))
            fileinfos = list(tmp.items())
    else:
        fileinfos = traverse_all_files(dir_name, [], tab_base_tag_box, img_path_depth)
    
    keyword = keyword.strip(" ")
    
    if opts.image_browser_scan_exif:
        cache_exif(fileinfos)
    
    if len(keyword) != 0:
        fileinfos = [x for x in fileinfos if keyword.lower() in x[0].lower()]
        filenames = [finfo[0] for finfo in fileinfos]
    
    if opts.image_browser_scan_exif:
        try:
            # Use the retry mechanism for database operations and capture returned fileinfos
            fileinfos = wib_db.execute_with_retry(lambda: _process_exif_data(fileinfos, exif_keyword, negative_prompt_search, use_regex, 
                                                              ranking_filter, ranking_filter_min, ranking_filter_max, 
                                                              aes_filter_min, aes_filter_max))
            filenames = [finfo[0] for finfo in fileinfos]
        except Exception as e:
            logger.error(f"Database error in get_all_images: {str(e)}")
            # Return what we have in case of error
            filenames = [finfo[0] for finfo in fileinfos]
    else:
        filenames = [finfo[0] for finfo in fileinfos]
    
    if sort_by == "date":
        if sort_order == up_symbol:
            fileinfos = sorted(fileinfos, key=lambda x: x[1].st_mtime)
        else:
            fileinfos = sorted(fileinfos, key=lambda x: -x[1].st_mtime)
        filenames = [finfo[0] for finfo in fileinfos]
    elif sort_by == "path name":
        if sort_order == up_symbol:
            fileinfos = sorted(fileinfos)
        else:
            fileinfos = sorted(fileinfos, reverse=True)
        filenames = [finfo[0] for finfo in fileinfos]
    elif sort_by == "random":
        random.shuffle(fileinfos)
        filenames = [finfo[0] for finfo in fileinfos]
    elif sort_by == "ranking":
        finfo_ranked = {}
        rankings = wib_db.load_ranking()
        for fi_info in fileinfos:
            finfo_ranked[fi_info[0]] = rankings.get(fi_info[0], "None")
        if sort_order == up_symbol:
            fileinfos = dict(sorted(finfo_ranked.items(), key=lambda x: (x[1], x[0])))
        else:
            fileinfos = dict(reversed(sorted(finfo_ranked.items(), key=lambda x: (x[1], x[0]))))
        filenames = [finfo for finfo in fileinfos]
    else:
        sort_values = {}
        if exif_cache:
            pattern = re.compile("(?<=" + re.escape(sort_by + ":") + ").*?(?=(,|$))", flags=re.DOTALL | re.IGNORECASE)
            for fi_info in fileinfos:
                match = pattern.search(exif_cache[fi_info[0]])
                if match:
                    sort_values[fi_info[0]] = match.group().strip()
                else:
                    sort_values[fi_info[0]] = "0"
            if sort_by == "aesthetic_score" or sort_by == "cfg scale":
                sort_float = True
            else:
                sort_float = False

            if sort_order == down_symbol:
                if sort_float:
                    fileinfos = [x for x in fileinfos if sort_values[x[0]] != "0"]
                    fileinfos.sort(key=lambda x: float(sort_values[x[0]]), reverse=True)
                    fileinfos = dict(fileinfos)
                else:
                    fileinfos = dict(reversed(sorted(fileinfos, key=lambda x: natural_keys(sort_values[x[0]]))))
            else:
                if sort_float:
                    fileinfos = [x for x in fileinfos if sort_values[x[0]] != "0"]
                    fileinfos.sort(key=lambda x: float(sort_values[x[0]]))
                    fileinfos = dict(fileinfos)
                else:
                    fileinfos = dict(sorted(fileinfos, key=lambda x: natural_keys(sort_values[x[0]])))
            filenames = [finfo for finfo in fileinfos]
        else:
            filenames = [finfo for finfo in fileinfos]
    return filenames

def _process_exif_data(fileinfos, exif_keyword, negative_prompt_search, use_regex, ranking_filter, ranking_filter_min, ranking_filter_max, aes_filter_min, aes_filter_max):
    """Helper function to process EXIF data with transaction handling"""
    with wib_db.transaction() as cursor:
        if len(exif_keyword) != 0:
            if use_regex:
                regex_error = False
                try:
                    test_re = re.compile(exif_keyword, re.DOTALL)
                except re.error as e:
                    regex_error = True
                    print(f"Regex error: {e}")
            if (use_regex and not regex_error) or not use_regex:
                if negative_prompt_search == "Yes":
                    fileinfos = [x for x in fileinfos if exif_search(exif_keyword, exif_cache[x[0]], use_regex)]
                else:
                    result = []
                    for file_info in fileinfos:
                        file_name = file_info[0]
                        file_exif = exif_cache[file_name]
                        file_exif_lc = file_exif.lower()
                        start_index = file_exif_lc.find(np)
                        end_index = file_exif.find("\n", start_index)
                        if negative_prompt_search == "Only":
                            start_index = start_index + len(np)
                            sub_string = file_exif[start_index:end_index].strip()
                            if exif_search(exif_keyword, sub_string, use_regex):
                                result.append(file_info)
                        else:
                            sub_string = file_exif[start_index:end_index].strip()
                            file_exif = file_exif.replace(sub_string, "")
                            
                            if exif_search(exif_keyword, file_exif, use_regex):
                                result.append(file_info)
                    fileinfos = result

        # Fill work files for further filtering
        if len(aes_filter_min) != 0 or len(aes_filter_max) != 0 or ranking_filter != "All":
            wib_db.fill_work_files(cursor, fileinfos)
        
        if len(aes_filter_min) != 0 or len(aes_filter_max) != 0:
            try:
                aes_filter_min_num = float(aes_filter_min)
            except ValueError:
                aes_filter_min_num = sys.float_info.min
            try:
                aes_filter_max_num = float(aes_filter_max)
            except ValueError:
                aes_filter_max_num = sys.float_info.max

            fileinfos = wib_db.filter_aes(cursor, fileinfos, aes_filter_min_num, aes_filter_max_num)
            
        if ranking_filter != "All":
            ranking_filter_min_num = 1
            ranking_filter_max_num = 5
            if ranking_filter == "Min-max":
                try:
                    ranking_filter_min_num = int(ranking_filter_min)
                except ValueError:
                    ranking_filter_min_num = 0
                try:
                    ranking_filter_max_num = int(ranking_filter_max)
                except ValueError:
                    ranking_filter_max_num = 0
                if ranking_filter_min_num < 1:
                    ranking_filter_min_num = 1
                if ranking_filter_max_num < 1 or ranking_filter_max_num > 5:
                    ranking_filter_max_num = 5

            fileinfos = wib_db.filter_ranking(cursor, fileinfos, ranking_filter, ranking_filter_min_num, ranking_filter_max_num)
    
    # Return the modified fileinfos list
    return fileinfos

def hash_image_path(image_path):
    image_path_hash = hashlib.md5(image_path.encode("utf-8")).hexdigest()
    cache_image_path = os.path.join(optimized_cache, image_path_hash + ".jpg")
    cache_video_path = os.path.join(optimized_cache, image_path_hash + "_video.jpg")
    return cache_image_path, cache_video_path 

def extract_video_frame(video_path, time, image_path):
    vidcap = cv2.VideoCapture(video_path)
    vidcap.set(cv2.CAP_PROP_POS_MSEC, time * 1000)  # time in seconds
    success, image = vidcap.read()
    if success:
        cv2.imwrite(image_path, image)
    return success

def get_thumbnail(image_video, image_list):
    global optimized_cache
    logger.debug(f"get_thumbnail with mode {image_video}")
    optimized_cache = os.path.join(tempfile.gettempdir(),"optimized")
    os.makedirs(optimized_cache,exist_ok=True)
    thumbnail_list = []
    for image_path in image_list:
        if (image_video == "image" and os.path.splitext(image_path)[1].lower() in image_ext_list) or (image_video == "video" and os.path.splitext(image_path)[1].lower() in video_ext_list):
            cache_image_path, cache_video_path = hash_image_path(image_path)
            if os.path.isfile(cache_image_path):
                thumbnail_list.append(cache_image_path)
            else:
                try:
                    if image_video == "image":
                        image = Image.open(image_path)
                    else:
                        extract_video_frame(image_path, 1, cache_video_path)
                        image = Image.open(cache_video_path)
                except OSError:
                    # If PIL cannot open the image, use the original path
                    thumbnail_list.append(image_path)
                    continue
                width, height = image.size
                left = (width - min(width, height)) / 2
                top = (height - min(width, height)) / 2
                right = (width + min(width, height)) / 2
                bottom = (height + min(width, height)) / 2
                thumbnail = image.crop((left, top, right, bottom)) if opts.image_browser_thumbnail_crop else ImageOps.pad(image, (max(width, height),max(width, height)), color="#000")
                thumbnail.thumbnail((opts.image_browser_thumbnail_size, opts.image_browser_thumbnail_size))

                if image_video == "video":
                    play_button_img = Image.new("RGBA", (100, 100), (0, 0, 0, 0))
                    play_button_draw = ImageDraw.Draw(play_button_img)
                    play_button_draw.polygon([(20, 20), (80, 50), (20, 80)], fill="white")
                    play_button_img = play_button_img.resize((50, 50))

                    button_for_img = Image.new("RGBA", thumbnail.size, (0, 0, 0, 0))
                    button_for_img.paste(play_button_img, (thumbnail.width - play_button_img.width, thumbnail.height - play_button_img.height), mask=play_button_img)
                    thumbnail_play = Image.alpha_composite(thumbnail.convert("RGBA"), button_for_img)
                    thumbnail.close()
                    thumbnail = thumbnail_play                    
                if thumbnail.mode != "RGB":
                    thumbnail = thumbnail.convert("RGB")
                try:
                    thumbnail.save(cache_image_path, "JPEG")
                    thumbnail_list.append(cache_image_path)
                except FileNotFoundError:
                    # Cannot save cache, use PIL object
                    thumbnail_list.append(thumbnail)
        else:
            thumbnail_list.append(image_path)
    return thumbnail_list

def get_gallery_thumbnails(image_list):
    if opts.image_browser_use_thumbnail:
        thumbnail_list = get_thumbnail("image", image_list)
    else:
        thumbnail_list = image_list
    thumbnail_list = get_thumbnail("video", thumbnail_list)
    return thumbnail_list

def set_tooltip_info(image_list):
    image_browser_img_info = {}
    with wib_db.transaction() as cursor:
        for filename in image_list:
            x, y = wib_db.select_x_y(cursor, filename)
            image_browser_img_info[filename] = {"x": x, "y": y}

    image_browser_img_info_json = json.dumps(image_browser_img_info)
    return image_browser_img_info_json

def get_image_page(img_path, page_index, filenames, keyword, sort_by, sort_order, tab_base_tag_box, img_path_depth, ranking_filter, ranking_filter_min, ranking_filter_max, aes_filter_min, aes_filter_max, exif_keyword, negative_prompt_search, use_regex):
    logger.debug("get_image_page")
    if not img_path:
        return [], page_index, [],  "", "",  "", 0, "", None, "", "[]", False, gr.update(visible=False)
        
    img_path, _ = pure_path(img_path)
    filenames = get_all_images(img_path, sort_by, sort_order, keyword, tab_base_tag_box, img_path_depth, ranking_filter, ranking_filter_min, ranking_filter_max, aes_filter_min, aes_filter_max, exif_keyword, negative_prompt_search, use_regex)
    page_index = int(page_index)
    length = len(filenames)
    max_page_index = math.ceil(length / num_of_imgs_per_page)
    page_index = max_page_index if page_index == -1 else page_index
    page_index = 1 if page_index < 1 else page_index
    page_index = max_page_index if page_index > max_page_index else page_index
    idx_frm = (page_index - 1) * num_of_imgs_per_page
    image_list = filenames[idx_frm:idx_frm + num_of_imgs_per_page]

    if opts.image_browser_scan_exif and opts.image_browser_img_tooltips:
        image_browser_img_info = set_tooltip_info(image_list)
    else:
        image_browser_img_info = "[]"

    thumbnail_list = get_gallery_thumbnails(image_list)

    visible_num = num_of_imgs_per_page if  idx_frm + num_of_imgs_per_page < length else length % num_of_imgs_per_page 
    visible_num = num_of_imgs_per_page if visible_num == 0 else visible_num

    load_info = "<div style='color:#999; font-size:10px' align='center'>"
    load_info += f"{length} images in this directory, divided into {int((length + 1) // num_of_imgs_per_page  + 1)} pages"
    load_info += "</div>"

    return filenames, gr.update(value=page_index, label=f"Page Index ({page_index}/{max_page_index})"), thumbnail_list,  "", "",  "", visible_num, gr.update(value=load_info, visible=bool(load_info)), None, json.dumps(image_list), image_browser_img_info, False, gr.update(visible=False)

def get_current_file(tab_base_tag_box, num, page_index, filenames):
    file = filenames[int(num) + int((page_index - 1) * num_of_imgs_per_page)]
    return file

def pnginfo2html(pnginfo, items):
    items = {**{"parameters": pnginfo}, **items}

    info = ""
    for key, text in items.items():
        info += f"""
            <div>
            <p><b>{plaintext_to_html(str(key))}</b></p>
            <p>{plaintext_to_html(str(text))}</p>
            </div>
            """.strip()+"\n"

    return info

def show_image_info(tab_base_tag_box, num, page_index, filenames, turn_page_switch, image_gallery):
    logger.debug(f"show_image_info: tab_base_tag_box, num, page_index, len(filenames), num_of_imgs_per_page: {tab_base_tag_box}, {num}, {page_index}, {len(filenames)}, {num_of_imgs_per_page}")

    video_checkbox_panel = False
    video_checkbox = False

    if version.parse(gr.__version__) < version.parse(gradio4):
        # Version for Gradio 3
        image_gallery = [image["name"] for image in image_gallery]
    elif version.parse(gr.__version__) >= version.parse(gradio4_new_gallery_syntax):
        # Most up-to-date version
        image_gallery = [image[0] for image in image_gallery]
    else:
        # Version for Gradio 4.0 - 4.15
        image_gallery = [image_gallery_element.image.path for image_gallery_element in image_gallery.root]

    if len(filenames) == 0:
        # This should only happen if webui was stopped and started again and the user clicks on one of the still displayed images.
        # The state with the filenames will be empty then. In that case we return None to prevent further errors and force a page refresh.
        turn_page_switch += 1
        file = None
        tm =  None
        hidden = ""
        info = ""
    else:
        file_num = int(num) + int(
            (page_index - 1) * num_of_imgs_per_page)
        if file_num >= len(filenames):
            # Last image to the right is deleted, page refresh
            turn_page_switch += 1
            file = None
            tm =  None
            hidden = ""
            info = ""
        else:
            file = filenames[file_num]
            tm =   "<div style='color:#999' align='right'>" + time.strftime("%Y-%m-%d %H:%M:%S",time.localtime(os.path.getmtime(file))) + "</div>"
            if os.path.splitext(file)[1].lower() in image_ext_list:
                hidden = file
                pnginfo = exif_cache.get(file)
                if pnginfo and not opts.image_browser_info_add:
                    items = {}
                    info = pnginfo2html(pnginfo, items)
                else:
                    try:
                        with Image.open(file) as image:
                            _, geninfo, info = modules.extras.run_pnginfo(image)
                    except UnidentifiedImageError as e:
                        info = ""
                        logger.warning(f"UnidentifiedImageError: {e}")
                if opts.image_browser_use_thumbnail:
                    image_gallery[int(num)] = filenames[file_num]
            else:
                cache_image_path, cache_video_path = hash_image_path(file)
                video_checkbox_panel = True
                hidden = cache_video_path
                info = ""

    return file, tm, num, hidden, turn_page_switch, info, image_gallery, video_checkbox, gr.update(visible=video_checkbox_panel)

def warning_style(warning):
    warning_html = f"<div style='color:red'>{warning}</div>"
    return warning_html

def change_dir_textbox(img_dir, path_recorder, load_switch, img_path_browser, img_path_depth):
    warning, main_panel, img_path_browser, path_recorder, load_switch, img_path, img_path_depth = change_dir("textbox", img_dir, path_recorder, load_switch, img_path_browser, img_path_depth)
    return gr.update(value=warning, visible=bool(warning)), gr.update(visible=main_panel), img_path_browser, path_recorder, load_switch, img_path, img_path_depth

def change_dir_dropdown(img_dir, path_recorder, load_switch, img_path_browser, img_path_depth):
    warning, main_panel, img_path_browser, path_recorder, load_switch, img_path, img_path_depth = change_dir("dropdown", img_dir, path_recorder, load_switch, img_path_browser, img_path_depth)
    return gr.update(value=warning, visible=bool(warning)), gr.update(visible=main_panel), img_path_browser, path_recorder, load_switch, img_path, img_path_depth

def change_dir(change_dir_type, img_dir, path_recorder, load_switch, img_path_browser, img_path_depth):
    warning = ""
    img_path_depth_org = img_path_depth

    # Not selected with dropdown and nothing in textbox
    if change_dir_type == "textbox" and not img_dir:
        warning = "Images directory is empty"   
        return warning_style(warning), False, img_path_browser, path_recorder, load_switch, img_dir, img_path_depth_org

    # Selected with dropdown, but nothing actually selected
    if change_dir_type == "dropdown" and (not img_dir or img_dir == none_select):
        return warning, True, gr.update(), path_recorder, load_switch, gr.update(), img_path_depth_org

    img_dir, img_path_depth = pure_path(img_dir)
    try:
        if os.path.exists(img_dir):
            try:
                f = os.listdir(img_dir)                
            except:
                warning = f"{img_dir} is not a directory"
        else:
            warning = "The directory does not exist"
    except:
        warning = "The format of the directory is incorrect"   
    if warning == "":
        load_switch += 1
        return warning, True, img_path_browser, path_recorder, load_switch, img_dir, img_path_depth
    else:
        return warning_style(warning), False, img_path_browser, path_recorder, load_switch, img_dir, img_path_depth_org

def update_move_text_one(btn):
    btn_text = " ".join(btn.split()[1:])
    return f"{copy_move[opts.image_browser_copy_image]} {btn_text}"

def update_move_text(favorites_btn, to_dir_btn):
    return update_move_text_one(favorites_btn), update_move_text_one(to_dir_btn)

def get_ranking(filename):
    ranking_value = wib_db.select_ranking(filename)
    return ranking_value, None

def img_file_name_changed(img_file_name, favorites_btn, to_dir_btn):
    ranking_current, ranking = get_ranking(img_file_name)
    favorites_btn, to_dir_btn = update_move_text(favorites_btn, to_dir_btn)

    return ranking_current, ranking, "", favorites_btn, to_dir_btn

def update_exif(img_file_name, key, value):
    image = Image.open(img_file_name)
    geninfo, items = images.read_info_from_image(image)  
    if geninfo is not None:
        if f"{key}: " in geninfo:
            if value == "None":
                geninfo = re.sub(f", {key}: \d+(\.\d+)*", "", geninfo)
            else:
                geninfo = re.sub(f"{key}: \d+(\.\d+)*", f"{key}: {value}", geninfo)
        else:
            geninfo = f"{geninfo}, {key}: {value}"
    
    original_time = os.path.getmtime(img_file_name)
    images.save_image(image, os.path.dirname(img_file_name), "", extension=os.path.splitext(img_file_name)[1][1:], info=geninfo, forced_filename=os.path.splitext(os.path.basename(img_file_name))[0], save_to_dirs=False)
    os.utime(img_file_name, (original_time, original_time))
    return geninfo

def update_ranking(img_file_name, ranking_current, ranking, img_file_info):
    # ranking = None is different than ranking = "None"! None means no radio button selected. "None" means radio button called "None" selected.
    if ranking is None or os.path.splitext(img_file_name)[1] not in image_ext_list:
        return ranking_current, None, img_file_info

    saved_ranking, _ = get_ranking(img_file_name)
    if saved_ranking != ranking:
        wib_db.update_ranking(img_file_name, ranking)
        if opts.image_browser_ranking_pnginfo:
            img_file_info = update_exif(img_file_name, "Ranking", ranking)
    return ranking, None, img_file_info

def show_video(video_checkbox, img_file_name):
    if video_checkbox:
        video_checkbox_visible = True
        video_filename = img_file_name
    else:
        video_checkbox_visible = False
        video_filename = None
    return gr.update(value=video_filename, visible=video_checkbox_visible)

def img_file_info_format_visibility(img_file_info_format):
    if img_file_info_format:
        img_file_info_visible = False
        img_file_info_formatted_visible = True
    else:
        img_file_info_visible = True
        img_file_info_formatted_visible = False
    return gr.update(visible=img_file_info_visible), gr.update(visible=img_file_info_formatted_visible)

def img_file_info_do_format(img_file_info):
    img_file_info_formatted = []
    prompt, negative_prompt, key_value_pairs = wib_db.split_exif_data(img_file_info)
    if key_value_pairs:
        key_value_pairs.append(("Prompt", prompt))
        key_value_pairs.append(("Negative prompt", negative_prompt))
        # Sort the key_value_pairs by the order in img_file_info_order
        img_file_info_order = opts.image_browser_info_order.split(",")
        key_value_pairs = sorted(key_value_pairs, key=lambda pair: (img_file_info_order.index(pair[0]) if pair[0] in img_file_info_order else len(img_file_info_order), pair[0]))
        img_file_info_formatted = key_value_pairs
    return img_file_info_formatted

def forge_classic_bind_buttons(buttons, send_image, send_generate_info):
    for tabname, button in buttons.items():
        source_text_component = send_generate_info if isinstance(send_generate_info, gr.components.Component) else None
        source_tabname = send_generate_info if isinstance(send_generate_info, str) else None

        register_paste_params_button(ParamBinding(paste_button=button, tabname=tabname, source_text_component=source_text_component, source_image_component=send_image, source_tabname=source_tabname))

def create_tab(tab: ImageBrowserTab, current_gr_tab: gr.Tab):
    global init, exif_cache, aes_cache, openoutpaint, controlnet, js_dummy_return, show_progress_setting
    dir_name = None
    others_dir = False
    maint = False
    standard_ui = True
    path_recorder = {}
    path_recorder_formatted = []
    path_recorder_unformatted = []
    
    if init:
        exif_cache = wib_db.load_exif_data(exif_cache)
        aes_cache = wib_db.load_exif_data_by_key(aes_cache, "aesthetic_score", "Score")
        init = False
    
    path_recorder, path_recorder_formatted, path_recorder_unformatted = read_path_recorder()
    openoutpaint = check_ext("openoutpaint")
    controlnet = check_ext("controlnet")

    if opts.image_browser_show_progress:
        show_progress_setting = "minimal"
    else:
        show_progress_setting = False

    if tab.name == "Others":
        others_dir = True
        standard_ui = False
    elif tab.name == "Maintenance":
        maint = True
        standard_ui = False
    else:
        dir_name = tab.path

    if standard_ui:
        dir_name = str(Path(dir_name))
        if not os.path.exists(dir_name) and tab.name != "All":
            os.makedirs(dir_name)

    with gr.Row():                 
        path_recorder = gr.State(path_recorder)
        with gr.Column(scale=10):
            warning_box = gr.HTML("", elem_id=f"{tab.base_tag}_image_browser_warning_box", elem_classes="imageBrowserWarning")

        with gr.Column(scale=5, visible=(tab.name==favorite_tab_name)):
            gr.HTML(f"<p>Favorites path from settings: {opts.outdir_save}")

    with gr.Row(visible=others_dir):
        with gr.Column(scale=10):
            img_path = gr.Textbox(dir_name, label="Images directory", placeholder="Input images directory", interactive=others_dir)
        with gr.Column(scale=1):
            img_path_depth = gr.Number(value="0", label="Sub directory depth")
        with gr.Column(scale=1):
            img_path_save_button = gr.Button(value="Add to / replace in saved directories")

    with gr.Row(visible=others_dir):
        with gr.Column(scale=10):
            img_path_browser = gr.Dropdown(choices=path_recorder_formatted, label="Saved directories")
        with gr.Column(scale=1):
            img_path_remove_button = gr.Button(value="Remove from saved directories")

    with gr.Row(visible=others_dir): 
        with gr.Column(scale=10):
            img_path_subdirs = gr.Dropdown(choices=[none_select], value=none_select, label="Sub directories", interactive=True, elem_id=f"{tab.base_tag}_img_path_subdirs")
        with gr.Column(scale=1):
            img_path_subdirs_button = gr.Button(value="Get sub directories")
    
    with gr.Row(visible=standard_ui, elem_id=f"{tab.base_tag}_image_browser") as main_panel:
        with gr.Column():  
            with gr.Row():    
                with gr.Column(scale=2):    
                    with gr.Row(elem_id=f"{tab.base_tag}_image_browser_gallery_controls") as gallery_controls_panel:
                        with gr.Column(scale=4, min_width=20):
                            first_page = gr.Button("First Page", elem_id=f"{tab.base_tag}_control_image_browser_first_page")
                        with gr.Column(scale=4, min_width=20):
                            prev_page = gr.Button("Prev Page", elem_id=f"{tab.base_tag}_control_image_browser_prev_page")
                        with gr.Row(elem_classes="page-index-panel"):
                            page_index = gr.Number(value=1, label="Page Index", elem_id=f"{tab.base_tag}_control_image_browser_page_index")
                        with gr.Column(scale=1, min_width=20, elem_classes="refresh-index-panel"):
                            refresh_index_button = ToolButton(value=refresh_symbol, elem_id=f"{tab.base_tag}_control_image_browser_refresh_index")
                        with gr.Column(scale=4, min_width=20):
                            next_page = gr.Button("Next Page", elem_id=f"{tab.base_tag}_control_image_browser_next_page")
                        with gr.Column(scale=4, min_width=20):
                            end_page = gr.Button("End Page", elem_id=f"{tab.base_tag}_control_image_browser_end_page") 
                    with gr.Row():
                        with gr.Column(scale=5, min_width=40, visible=False) as ranking_panel:
                            with gr.Row():
                                with gr.Column(scale=1, min_width=20):
                                    ranking_current = gr.Textbox(value="None", label="Current ranking", interactive=False)
                                with gr.Column(scale=4, min_width=20):
                                    ranking = gr.Radio(choices=["1", "2", "3", "4", "5", "None"], label="Set ranking to", elem_id=f"{tab.base_tag}_control_image_browser_ranking", interactive=True)
                        with gr.Column(scale=1, min_width=20, visible=False) as video_checkbox_panel:
                            video_checkbox = gr.Checkbox(value=False, label="Show video frame", elem_id=f"{tab.base_tag}_image_browser_video_checkbox")
                        with gr.Column(scale=5, min_width=40):
                            gr.HTML("&nbsp")
                    if opts.image_browser_video_pos == "Above":
                        with gr.Row():
                            video_element = gr.Video(visible=False, width=opts.image_browser_video_x, height=opts.image_browser_video_y)
                    with gr.Row():
                        if version.parse(gr.__version__) < version.parse(gradio3_new_gallery_syntax):
                            # Version for Gradio 3
                            image_gallery = gr.Gallery(show_label=False, elem_id=f"{tab.base_tag}_image_browser_gallery").style(columns=opts.image_browser_page_columns, height=("max-content" if opts.image_browser_height_auto else None))
                        elif version.parse(gr.__version__) >= version.parse(gradio4_new_gallery_syntax):
                            # Most up-to-date version
                            image_gallery = gr.Gallery(show_label=False, elem_id=f"{tab.base_tag}_image_browser_gallery", interactive=False, columns=opts.image_browser_page_columns, height=("max-content" if opts.image_browser_height_auto else None))
                        else:
                            # Version for Gradio 4.0 - 4.15
                            image_gallery = gr.Gallery(show_label=False, elem_id=f"{tab.base_tag}_image_browser_gallery", columns=opts.image_browser_page_columns, height=("max-content" if opts.image_browser_height_auto else None))
                    if opts.image_browser_video_pos == "Below":
                        with gr.Row():
                            video_element = gr.Video(visible=False, width=opts.image_browser_video_x, height=opts.image_browser_video_y)
                    with gr.Row() as delete_panel:
                        with gr.Column(scale=1):
                            delete_num = gr.Number(value=1, interactive=True, label="delete next", elem_id=f"{tab.base_tag}_image_browser_del_num")
                            delete_confirm = gr.Checkbox(value=False, label="also delete off-screen images")
                        with gr.Column(scale=3):
                            delete = gr.Button("Delete", elem_id=f"{tab.base_tag}_image_browser_del_img_btn")
                    with gr.Row() as info_add_panel:
                        with gr.Box(visible=opts.image_browser_info_add):
                            gr.HTML("<h3>Additional Generation Info</h3>")
                            img_file_info_add = gr.HTML()

                with gr.Column(scale=1, elem_classes="right-column-panel"): 
                    with gr.Row(elem_classes="sort-panel") as sort_panel:
                        sort_by = gr.Dropdown(value="date", choices=["path name", "date", "aesthetic_score", "random", "cfg scale", "steps", "seed", "sampler", "size", "model", "model hash", "ranking"], label="Sort by")
                        sort_order = ToolButton(value=down_symbol)
                    with gr.Row() as filename_search_panel:
                        filename_keyword_search = gr.Textbox(value="", label="Filename keyword search")
                    with gr.Box() as exif_search_panel:
                        with gr.Row():
                                exif_keyword_search = gr.Textbox(value="", label="EXIF keyword search")
                                negative_prompt_search = gr.Radio(value="No", choices=["No", "Yes", "Only"], label="Search negative prompt", interactive=True)
                        with gr.Row(elem_classes="exif-search-panel"):
                                use_regex = gr.Checkbox(value=False, label=r"regex - e.g. ^(?!.*Hires).*$")
                    with gr.Box() as ranking_filter_panel:
                        with gr.Row():
                            ranking_filter = gr.Radio(value="All", choices=["All", "1", "2", "3", "4", "5", "None", "Min-max"], label="Ranking filter", interactive=True)
                        with gr.Row():
                            with gr.Column(scale=2, min_width=20):
                                ranking_filter_min = gr.Number(value="1", label="Minimum ranking", interactive=False, elem_classes="ranking-filter-input")
                            with gr.Column(scale=2, min_width=20):
                                ranking_filter_max = gr.Number(value="5", label="Maximum ranking", interactive=False, elem_classes="ranking-filter-input")
                        with gr.Row():
                            with gr.Column():
                                gr.HTML("<p class='no-gap-top mb-0 text-subdued'>Choose Min-max to activate these controls<p>")
                    with gr.Box() as aesthetic_score_filter_panel:
                        with gr.Row():
                            aes_filter_min = gr.Textbox(value="", label="Minimum score")
                            aes_filter_max = gr.Textbox(value="", label="Maximum score")
                    with gr.Box() as generation_info_panel:
                        with gr.Row():
                            img_file_info_format = gr.Checkbox(value=opts.image_browser_info_format, label="Formatted display")
                        with gr.Row():
                            img_file_info = gr.Textbox(label="Generation Info", interactive=False, lines=6, visible=not opts.image_browser_info_format)
                            img_file_info_formatted = gr.DataFrame(label="Generation Info", headers=["Key", "Value"], wrap=True, interactive=False, visible=opts.image_browser_info_format, elem_classes="image_browser_file_info_formatted")
                    with gr.Row() as filename_panel:
                        img_file_name = gr.Textbox(value="", label="File Name", interactive=False)
                    with gr.Row() as filetime_panel:
                        img_file_time= gr.HTML()
                    with gr.Row() as open_folder_panel:
                        if tab.name == "All":
                            open_folder_button = gr.Button(folder_symbol, visible=False)
                        else:
                            open_folder_button = gr.Button(folder_symbol, visible=standard_ui or others_dir)
                            gr.HTML("&nbsp")
                            gr.HTML("&nbsp")
                            gr.HTML("&nbsp")
                    with gr.Row(elem_id=f"{tab.base_tag}_image_browser_button_panel", visible=False) as button_panel:
                        with gr.Column():
                            with gr.Row():
                                if tab.name == favorite_tab_name:
                                    favorites_btn_show = False
                                else:
                                    favorites_btn_show = True
                                favorites_btn = gr.Button(f"{copy_move[opts.image_browser_copy_image]} to favorites", elem_id=f"{tab.base_tag}_image_browser_favorites_btn", visible=favorites_btn_show)
                                try:
                                    send_to_buttons = sendto.create_buttons(["txt2img", "img2img", "inpaint", "extras"])
                                except:
                                    pass
                                sendto_openoutpaint = gr.Button("Send to openOutpaint", elem_id=f"{tab.base_tag}_image_browser_openoutpaint_btn", visible=openoutpaint)
                            with gr.Row(visible=controlnet):
                                sendto_controlnet_txt2img = gr.Button("Send to txt2img ControlNet", visible=controlnet)
                                sendto_controlnet_img2img = gr.Button("Send to img2img ControlNet", visible=controlnet)
                            with gr.Row(visible=controlnet):
                                if "control_net_unit_count" in opts.data:
                                    controlnet_max = opts.data.get("control_net_unit_count", 3)
                                else:
                                    controlnet_max = opts.data.get("control_net_max_models_num", 3)
                                sendto_controlnet_num = gr.Dropdown([str(i) for i in range(controlnet_max)], label="ControlNet number", value="0", interactive=True, visible=(controlnet and controlnet_max > 1))
                                if controlnet_max is None:
                                    sendto_controlnet_type = gr.Textbox(value="none", visible=False)
                                elif controlnet_max == 1:
                                    sendto_controlnet_type = gr.Textbox(value="single", visible=False)
                                else:
                                    sendto_controlnet_type = gr.Textbox(value="multiple", visible=False)
                    with gr.Row(elem_id=f"{tab.base_tag}_image_browser_to_dir_panel", visible=False) as to_dir_panel:
                        with gr.Column():
                            with gr.Row():
                                to_dir_path = gr.Textbox(label="Directory path")
                            with gr.Row():
                                to_dir_saved = gr.Dropdown(choices=path_recorder_unformatted, label="Saved directories")
                            with gr.Row():
                                to_dir_btn = gr.Button(f"{copy_move[opts.image_browser_copy_image]} to directory", elem_id=f"{tab.base_tag}_image_browser_to_dir_btn")

                    with gr.Row():
                        collected_warning = gr.HTML()

                    with gr.Row(visible=False):
                        renew_page = gr.Button("Renew Page", elem_id=f"{tab.base_tag}_image_browser_renew_page")
                        visible_img_num = gr.Number()                     
                        tab_base_tag_box = gr.Textbox(tab.base_tag)
                        image_index = gr.Textbox(value=-1, elem_id=f"{tab.base_tag}_image_browser_image_index")
                        set_index = gr.Button("set_index", elem_id=f"{tab.base_tag}_image_browser_set_index")
                        filenames = gr.State([])
                        hidden = gr.Image(type="pil", elem_id=f"{tab.base_tag}_image_browser_hidden_image")
                        image_page_list = gr.Textbox(elem_id=f"{tab.base_tag}_image_browser_image_page_list")
                        info1 = gr.Textbox()
                        info2 = gr.Textbox()
                        # turn_page_switch: reload page at thumbnail overview, requests add 1 to trigger change-event
                        turn_page_switch = gr.Number(value=1, label="turn_page_switch")
                        load_switch = gr.Number(value=1, label="load_switch")
                        to_dir_load_switch = gr.Number(value=1, label="to_dir_load_switch")
                        to_dir_load_switch_panel = gr.Checkbox(value=True, label="to_dir_load_switch_panel")
                        select_image = gr.Number(value=1)
                        img_path_add = gr.Textbox(value="add")
                        img_path_remove = gr.Textbox(value="remove")
                        favorites_path = gr.Textbox(value=opts.outdir_save)
                        mod_keys = ""
                        if opts.image_browser_mod_ctrl_shift:
                            mod_keys = f"{mod_keys}CS"
                        elif opts.image_browser_mod_shift:
                            mod_keys = f"{mod_keys}S"
                        image_browser_mod_keys = gr.Textbox(value=mod_keys, elem_id=f"{tab.base_tag}_image_browser_mod_keys")
                        image_browser_prompt = gr.Textbox(elem_id=f"{tab.base_tag}_image_browser_prompt")
                        image_browser_neg_prompt = gr.Textbox(elem_id=f"{tab.base_tag}_image_browser_neg_prompt")
                        js_logs = gr.Textbox()
                        image_browser_img_info = gr.Textbox(value="[]", elem_id=f"{tab.base_tag}_image_browser_img_info")

    # Maintenance tab
    with gr.Row(visible=maint): 
        with gr.Column(scale=4):
            gr.HTML(f"{caution_symbol} Caution: You should only use these options if you know what you are doing. {caution_symbol}")
        with gr.Column(scale=3):
            maint_wait = gr.HTML("Status:")
        with gr.Column(scale=7):
            gr.HTML("&nbsp")
    with gr.Row(visible=maint): 
        maint_last_msg = gr.Textbox(label="Last message", interactive=False)
    with gr.Row(visible=maint): 
        with gr.Column(scale=1):
            maint_exif_rebuild = gr.Button(value="Rebuild exif cache")
        with gr.Column(scale=1):
            maint_exif_delete_0 = gr.Button(value="Delete 0-entries from exif cache")
        with gr.Column(scale=10):
            gr.HTML(visible=False)
    with gr.Row(visible=maint): 
        with gr.Column(scale=2):
            maint_update_dirs = gr.Button(value="Update directory names in database")
        with gr.Column(scale=2, min_width=40):
            maint_update_dirs_path_recorder = gr.Checkbox(value=True, label="path_recorder")
        with gr.Column(scale=2, min_width=40):
            maint_update_dirs_exif_data = gr.Checkbox(value=True, label="exif_data")
        with gr.Column(scale=2, min_width=40):
            maint_update_dirs_ranking = gr.Checkbox(value=True, label="ranking")
        with gr.Column(scale=10):
            maint_update_dirs_from = gr.Textbox(label="From (full path)")
        with gr.Column(scale=10):
            maint_update_dirs_to = gr.Textbox(label="to (full path)")
    with gr.Row(visible=maint): 
        with gr.Column(scale=1):
            maint_recreate_hash = gr.Button(value="Recreate hash for existing files")
        with gr.Column(scale=10):
            gr.HTML(visible=False)
    with gr.Row(visible=maint): 
        with gr.Column(scale=1):
            maint_reapply_ranking = gr.Button(value="Reapply ranking after moving files")
        with gr.Column(scale=10):
            gr.HTML(visible=False)
    with gr.Row(visible=maint): 
        with gr.Column(scale=1):
            maint_restart_debug = gr.Button(value="Restart debug")
        with gr.Column(scale=10):
            gr.HTML(visible=False)
    with gr.Row(visible=maint): 
        with gr.Column(scale=1):
            maint_get_js_logs = gr.Button(value="Get javascript logs")
        with gr.Column(scale=10):
            maint_show_logs = gr.Textbox(label="Javascript logs", lines=10, interactive=False)
    with gr.Row(visible=False): 
        with gr.Column(scale=1):
            maint_rebuild_ranking = gr.Button(value="Rebuild ranking from exif info")
        with gr.Column(scale=10):
            gr.HTML(visible=False)

    # Hide components based on opts.image_browser_hidden_components
    hidden_component_map = {
        "Sort by": sort_panel,
        "Filename keyword search": filename_search_panel,
        "EXIF keyword search": exif_search_panel,
        "Ranking Filter": ranking_filter_panel,
        "Aesthestic Score": aesthetic_score_filter_panel,
        "Generation Info": generation_info_panel,
        "File Name": filename_panel,
        "File Time": filetime_panel,
        "Open Folder": open_folder_panel,
        "Send to buttons": button_panel,
        "Copy to directory": to_dir_panel,
        "Gallery Controls Bar": gallery_controls_panel,
        "Ranking Bar": ranking_panel,
        "Delete Bar": delete_panel,
        "Additional Generation Info": info_add_panel
    }

    if set(hidden_component_map.keys()) != set(components_list):
        logger.warning(f"Invalid items present in either hidden_component_map or components_list. Make sure when adding new components they are added to both.")

    override_hidden = set()
    if hasattr(opts, "image_browser_hidden_components"):
        for item in opts.image_browser_hidden_components:
            hidden_component_map[item].visible = False
            override_hidden.add(hidden_component_map[item])

    change_dir_outputs = [warning_box, main_panel, img_path_browser, path_recorder, load_switch, img_path, img_path_depth]
    img_path.submit(change_dir_textbox, inputs=[img_path, path_recorder, load_switch, img_path_browser, img_path_depth], outputs=change_dir_outputs, show_progress=show_progress_setting)
    img_path_browser.change(change_dir_dropdown, inputs=[img_path_browser, path_recorder, load_switch, img_path_browser, img_path_depth], outputs=change_dir_outputs, show_progress=show_progress_setting)
    to_dir_saved.change(change_dir_dropdown, inputs=[to_dir_saved, path_recorder, to_dir_load_switch, to_dir_saved, img_path_depth], outputs=[warning_box, to_dir_load_switch_panel, to_dir_saved, path_recorder, to_dir_load_switch, to_dir_path, img_path_depth], show_progress=show_progress_setting)

    #delete
    delete.click(
        fn=delete_image,
        inputs=[tab_base_tag_box, delete_num, img_file_name, filenames, image_index, visible_img_num, delete_confirm, turn_page_switch, image_page_list],
        outputs=[filenames, delete_num, turn_page_switch, visible_img_num, image_gallery, select_image, image_page_list],
        show_progress=show_progress_setting
    ).then(
        fn=None,
        _js="image_browser_select_image",
        inputs=[tab_base_tag_box, image_index, select_image],
        outputs=[js_dummy_return],
        show_progress=show_progress_setting
    )

    to_dir_btn.click(save_image, inputs=[img_file_name, filenames, page_index, turn_page_switch, to_dir_path], outputs=[collected_warning, filenames, page_index, turn_page_switch], show_progress=show_progress_setting)
    #turn page
    first_page.click(lambda s:(1, s + 1) , inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    next_page.click(lambda p, s: (p + 1, s + 1), inputs=[page_index, turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    prev_page.click(lambda p, s: (p - 1, s + 1), inputs=[page_index, turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    end_page.click(lambda s: (-1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    load_switch.change(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    filename_keyword_search.submit(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    exif_keyword_search.submit(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    ranking_filter_min.submit(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    ranking_filter_max.submit(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    aes_filter_min.submit(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    aes_filter_max.submit(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    sort_by.change(lambda s:(1, s + 1), inputs=[turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    page_index.submit(lambda s: s + 1, inputs=[turn_page_switch], outputs=[turn_page_switch], show_progress=show_progress_setting)
    renew_page.click(lambda s: s + 1, inputs=[turn_page_switch], outputs=[turn_page_switch], show_progress=show_progress_setting)
    refresh_index_button.click(lambda p, s:(p, s + 1), inputs=[page_index, turn_page_switch], outputs=[page_index, turn_page_switch], show_progress=show_progress_setting)
    img_path_depth.change(lambda s: s + 1, inputs=[turn_page_switch], outputs=[turn_page_switch], show_progress=show_progress_setting)

    hide_on_thumbnail_view = [delete_panel, button_panel, ranking_panel, to_dir_panel, info_add_panel]

    sort_order.click(
        fn=sort_order_flip,
        inputs=[turn_page_switch, sort_order],
        outputs=[page_index, turn_page_switch, sort_order],
        show_progress=show_progress_setting
    )
    ranking_filter.change(
        fn=ranking_filter_settings,
        inputs=[page_index, turn_page_switch, ranking_filter],
        outputs=[page_index, turn_page_switch, ranking_filter_min, ranking_filter_max],
        show_progress=show_progress_setting
    )
    img_file_info_format.change(
        fn=img_file_info_format_visibility,
        inputs=[img_file_info_format],
        outputs=[img_file_info, img_file_info_formatted],
        show_progress=show_progress_setting
    )
    img_file_info.change(
        fn=img_file_info_do_format,
        inputs=[img_file_info],
        outputs=[img_file_info_formatted],
        show_progress=show_progress_setting
    )

    # Others
    img_path_subdirs_button.click(
        fn=img_path_subdirs_get, 
        inputs=[img_path], 
        outputs=[img_path_subdirs],
        show_progress=show_progress_setting
    )
    img_path_subdirs.change(
        fn=change_dir_dropdown, 
        inputs=[img_path_subdirs, path_recorder, load_switch, img_path_browser, img_path_depth], 
        outputs=change_dir_outputs,
        show_progress=show_progress_setting
    )
    img_path_save_button.click(
        fn=img_path_add_remove, 
        inputs=[img_path, path_recorder, img_path_add, img_path_depth], 
        outputs=[path_recorder, img_path_browser],
        show_progress=show_progress_setting
    )
    img_path_remove_button.click(
        fn=img_path_add_remove, 
        inputs=[img_path, path_recorder, img_path_remove, img_path_depth],
        outputs=[path_recorder, img_path_browser],
        show_progress=show_progress_setting
    )
    maint_exif_rebuild.click(
        fn=exif_rebuild,
        inputs=[maint_wait],
        outputs=[maint_wait, maint_last_msg],
        show_progress=True
    )
    maint_exif_delete_0.click(
        fn=exif_delete_0,
        inputs=[maint_wait],
        outputs=[maint_wait, maint_last_msg],
        show_progress=True
    )
    maint_update_dirs.click(
        fn=exif_update_dirs,
        inputs=[maint_update_dirs_path_recorder, maint_update_dirs_exif_data, maint_update_dirs_ranking, maint_update_dirs_from, maint_update_dirs_to, maint_wait],
        outputs=[maint_wait, maint_last_msg],
        show_progress=True
    )
    maint_recreate_hash.click(
        fn=recreate_hash,
        inputs=[maint_wait],
        outputs=[maint_wait, maint_last_msg],
        show_progress=True
    )
    maint_reapply_ranking.click(
        fn=reapply_ranking,
        inputs=[path_recorder, maint_wait],
        outputs=[maint_wait, maint_last_msg],
        show_progress=True
    )
    maint_restart_debug.click(
        fn=restart_debug,
        inputs=[maint_wait],
        outputs=[maint_wait, maint_last_msg],
        show_progress=True
    )
    maint_get_js_logs.click(
        fn=js_logs_output,
        _js="get_js_logs",
        inputs=[js_logs],
        outputs=[maint_show_logs],
        show_progress=True
    )

    # other functions
    set_index.click(
        fn=show_image_info,
        _js="image_browser_get_current_img",
        inputs=[tab_base_tag_box, image_index, page_index, filenames, turn_page_switch, image_gallery],
        outputs=[img_file_name, img_file_time, image_index, hidden, turn_page_switch, img_file_info_add, image_gallery, video_checkbox, video_checkbox_panel],
        show_progress=show_progress_setting
    ).then(
        fn=None,
        _js="image_browser_img_show_progress_update",
        inputs=[tab_base_tag_box],
        outputs=[js_dummy_return],
        show_progress=show_progress_setting
    )

    set_index.click(fn=lambda:(gr.update(visible=delete_panel not in override_hidden), gr.update(visible=button_panel not in override_hidden), gr.update(visible=ranking_panel not in override_hidden), gr.update(visible=to_dir_panel not in override_hidden), gr.update(visible=info_add_panel not in override_hidden)), inputs=None, outputs=hide_on_thumbnail_view, show_progress=show_progress_setting)

    favorites_btn.click(save_image, inputs=[img_file_name, filenames, page_index, turn_page_switch, favorites_path], outputs=[collected_warning, filenames, page_index, turn_page_switch], show_progress=show_progress_setting)
    img_file_name.change(img_file_name_changed, inputs=[img_file_name, favorites_btn, to_dir_btn], outputs=[ranking_current, ranking, collected_warning, favorites_btn, to_dir_btn], show_progress=show_progress_setting)
   
    hidden.change(fn=run_pnginfo, inputs=[hidden, img_path, img_file_name], outputs=[info1, img_file_info, info2, image_browser_prompt, image_browser_neg_prompt], show_progress=show_progress_setting)
    
    #ranking
    ranking.change(update_ranking, inputs=[img_file_name, ranking_current, ranking, img_file_info], outputs=[ranking_current, ranking, img_file_info], show_progress=show_progress_setting)

    try:
        sendto.bind_buttons(send_to_buttons, hidden, img_file_info)
    except:
        try:
            forge_classic_bind_buttons(send_to_buttons, hidden, img_file_info)
        except:
            pass
    
    if standard_ui:
        current_gr_tab.select(
            fn=tab_select, 
            inputs=[],
            outputs=[path_recorder, to_dir_saved],
            show_progress=show_progress_setting
        )
        open_folder_button.click(
            fn=lambda: open_folder(dir_name),
            inputs=[],
            outputs=[],
            show_progress=show_progress_setting
        )
    elif others_dir:
        open_folder_button.click(
            fn=open_folder,
            inputs=[img_path],
            outputs=[],
            show_progress=show_progress_setting
        )
    if standard_ui or others_dir:
        turn_page_switch.change(
            fn=get_image_page, 
            inputs=[img_path, page_index, filenames, filename_keyword_search, sort_by, sort_order, tab_base_tag_box, img_path_depth, ranking_filter, ranking_filter_min, ranking_filter_max, aes_filter_min, aes_filter_max, exif_keyword_search, negative_prompt_search, use_regex], 
            outputs=[filenames, page_index, image_gallery, img_file_name, img_file_time, img_file_info, visible_img_num, warning_box, hidden, image_page_list, image_browser_img_info, video_checkbox, video_checkbox_panel],
            show_progress=show_progress_setting
        ).then(
            fn=None,
            _js="image_browser_turnpage",
            inputs=[tab_base_tag_box],
            outputs=[js_dummy_return],
            show_progress=show_progress_setting
        )
        turn_page_switch.change(fn=lambda:(gr.update(visible=False), gr.update(visible=False), gr.update(visible=False), gr.update(visible=False), gr.update(visible=False)), inputs=None, outputs=hide_on_thumbnail_view, show_progress=show_progress_setting)
        sendto_openoutpaint.click(
            fn=None,
            inputs=[tab_base_tag_box, image_index, image_browser_prompt, image_browser_neg_prompt],
            outputs=[js_dummy_return],
            _js="image_browser_openoutpaint_send",
            show_progress=show_progress_setting
        )
        sendto_controlnet_txt2img.click(
            fn=None,
            inputs=[tab_base_tag_box, image_index, sendto_controlnet_num, sendto_controlnet_type],
            outputs=[js_dummy_return],
            _js="image_browser_controlnet_send_txt2img",
            show_progress=show_progress_setting
        )
        sendto_controlnet_img2img.click(
            fn=None,
            inputs=[tab_base_tag_box, image_index, sendto_controlnet_num, sendto_controlnet_type],
            outputs=[js_dummy_return],
            _js="image_browser_controlnet_send_img2img",
            show_progress=show_progress_setting
        )
        video_checkbox.change(
            fn=show_video, 
            inputs=[video_checkbox, img_file_name],
            outputs=[video_element],
            show_progress=show_progress_setting
        )


def run_pnginfo(image, image_path, image_file_name):
    if image is None or os.path.splitext(image_file_name)[1].lower() not in image_ext_list:
        return "", "", "", "", ""
    try:
        geninfo, items = images.read_info_from_image(image)
        info = pnginfo2html(geninfo, items)
    except UnidentifiedImageError as e:
        geninfo = None
        info = ""
    
    if geninfo is None:
        try:
            filename = os.path.splitext(image_file_name)[0] + ".txt"
            geninfo = ""
            with open(filename) as f:
                for line in f:
                    geninfo += line
        except Exception:
            logger.warning(f"run_pnginfo: No EXIF in image or txt file")

    if openoutpaint:
        prompt, neg_prompt = wib_db.select_prompts(image_file_name)
        if prompt == "0":
            prompt = ""
        if neg_prompt == "0":
            neg_prompt = ""
    else:
        prompt = ""
        neg_prompt = ""

    return "", geninfo, info, prompt, neg_prompt


def on_ui_tabs():
    global num_of_imgs_per_page, loads_files_num, js_dummy_return
    num_of_imgs_per_page = int(opts.image_browser_page_columns * opts.image_browser_page_rows)
    loads_files_num = int(opts.image_browser_pages_perload * num_of_imgs_per_page)
    with gr.Blocks(analytics_enabled=False) as image_browser:
        if version.parse(gr.__version__) < version.parse(gradio_min):
            gr.HTML(f'<p style="color: red; font-weight: bold;">You are running Gradio version {gr.__version__}. This version of the extension requires at least Gradio version {gradio_min}.</p><p style="color: red; font-weight: bold;">For more details see <a href="https://github.com/AlUlkesh/stable-diffusion-webui-images-browser/issues/116#issuecomment-1493259585" target="_blank">https://github.com/AlUlkesh/stable-diffusion-webui-images-browser/issues/116#issuecomment-1493259585</a></p>')
        else:
            with gr.Tabs(elem_id="image_browser_tabs_container") as tabs:
                js_dummy_return = gr.Textbox(interactive=False, visible=False)
                for i, tab in enumerate(tabs_list):
                    with gr.Tab(tab.name, elem_id=f"{tab.base_tag}_image_browser_container") as current_gr_tab:
                        with gr.Blocks(analytics_enabled=False):
                            create_tab(tab, current_gr_tab)
            gr.Checkbox(value=opts.image_browser_preload, elem_id="image_browser_preload", visible=False)
            gr.Textbox(",".join( [tab.base_tag for tab in tabs_list] ), elem_id="image_browser_tab_base_tags_list", visible=False)
            gr.Checkbox(value=opts.image_browser_swipe, elem_id=f"image_browser_swipe", visible=False)

            javascript_level_value, (javascript_level, javascript_level_text) = debug_levels(arg_level="javascript")
            level_value, (level, level_text) = debug_levels(arg_text=opts.image_browser_debug_level)
            if level_value >= javascript_level_value:
                debug_level_option = level
            else:
                debug_level_option = ""
            gr.Textbox(value=debug_level_option, elem_id="image_browser_debug_level_option", visible=False)

    # Webui's ui_loadsave uses gradio labels as keys, this does not work with image browser, as the same labels are used on different tabs
    # For this reason the do_not_save_to_config attribute is added to each gradio element
    for key, value in image_browser.blocks.items():
        setattr(value, "do_not_save_to_config", True)

    return (image_browser, "Image Browser", "image_browser"),

def move_setting(cur_setting_name, old_setting_name, option_info, section, added):
    try:
        old_value = shared.opts.__getattr__(old_setting_name)
    except AttributeError:
        old_value = None
    try:
        new_value = shared.opts.__getattr__(cur_setting_name)
    except AttributeError:
        new_value = None
    if old_value is not None and new_value is None:
        # Add new option
        shared.opts.add_option(cur_setting_name, shared.OptionInfo(*option_info, section=section))
        shared.opts.__setattr__(cur_setting_name, old_value)
        added = added + 1
        # Remove old option
        shared.opts.data.pop(old_setting_name, None)

    return added

def on_ui_settings():
    # [current setting_name], [old setting_name], [default], [label], [component], [component_args]
    active_tabs_description = f"List of active tabs (separated by commas). Available options are {', '.join(default_tab_options)}. Custom folders are also supported by specifying their path."
    debug_level_choices = []
    for i in range(len(debug_level_types)):
        level_value, (level, level_text) = debug_levels(arg_value=i)
        debug_level_choices.append(level_text)

    image_browser_options = [
        ("image_browser_active_tabs", None, ", ".join(default_tab_options), active_tabs_description),
        ("image_browser_hidden_components", None, [], "Select components to hide", DropdownMulti, lambda: {"choices": components_list}),
        ("image_browser_with_subdirs", "images_history_with_subdirs", True, "Include images in sub directories"),
        ("image_browser_preload", "images_history_preload", False, "Preload images at startup for first tab"),
        ("image_browser_copy_image", "images_copy_image", False, "Move buttons copy instead of move"),
        ("image_browser_delete_message", "images_delete_message", True, "Print image deletion messages to the console"),
        ("image_browser_txt_files", "images_txt_files", True, "Move/Copy/Delete matching .txt files"),
        ("image_browser_debug_level", None, debug_level_choices[0], "Debug level", gr.Dropdown, lambda: {"choices": debug_level_choices}),
        ("image_browser_delete_recycle", "images_delete_recycle", True, "Use recycle bin when deleting images"),
        ("image_browser_scan_exif", "images_scan_exif", True, "Scan Exif-/.txt-data (initially slower, but required for many features to work)"),
        ("image_browser_mod_shift", None, False, "Change CTRL keybindings to SHIFT"),
        ("image_browser_mod_ctrl_shift", None, False, "or to CTRL+SHIFT"),
        ("image_browser_swipe", None, False, "Swipe left/right navigates to the next image"),
        ("image_browser_ranking_pnginfo", None, False, "Save ranking in image's pnginfo"),
        ("image_browser_page_columns", "images_history_page_columns", 6, "Number of columns on the page"),
        ("image_browser_page_rows", "images_history_page_rows", 6, "Number of rows on the page"),
        ("image_browser_pages_perload", "images_history_pages_perload", 20, "Minimum number of pages per load"),
        ("image_browser_height_auto", None, False, "Use automatic height for gallery (requires Gradio >= 3.36.0)"),
        ("image_browser_use_thumbnail", None, False, "Use optimized images in the thumbnail interface (significantly reduces the amount of data transferred)"),
        ("image_browser_thumbnail_size", None, 200, "Size of the thumbnails (px)"),
        ("image_browser_thumbnail_crop", None, False, "Crop thumbnail to square"),
        ("image_browser_img_tooltips", None, True, "Enable thumbnail tooltips"),
        ("image_browser_show_progress", None, True, "Show progress indicator"),
        ("image_browser_info_format", None, True, "Initially display Generation Info as formatted"),
        ("image_browser_info_order", None, "Prompt,Negative prompt,Model,VAE,Sampler,Schedule,Steps,CFG scale,Seed,Size", "Display order for Generation Info as formatted"),
        ("image_browser_info_add", None, False, "Show Additional Generation Info"),        
        ("image_browser_video_pos", None, "Above", "Video above or below gallery", gr.Dropdown, lambda: {"choices": ["Above", "Below"]}),
        ("image_browser_video_x", None, 640, "Video player width (px)"),
        ("image_browser_video_y", None, 640, "Video player height (px)"),
    ]

    section = ("image-browser", "Image Browser")
    # Move historic setting names to current names
    added = 0
    for cur_setting_name, old_setting_name, *option_info in image_browser_options:
        if old_setting_name is not None:
            added = move_setting(cur_setting_name, old_setting_name, option_info, section, added)
    if added > 0:
        shared.opts.save(shared.config_filename)

    for cur_setting_name, _, *option_info in image_browser_options:
        shared.opts.add_option(cur_setting_name, shared.OptionInfo(*option_info, section=section))

script_callbacks.on_ui_settings(on_ui_settings)
script_callbacks.on_ui_tabs(on_ui_tabs)
