-- ============================================================================
-- Universal OBS Markers & Screenshots Plugin (compatible with LetsPlayManager)
-- OBS Studio 29.0+ (Windows / Linux)
-- ============================================================================

local obs = obslua

-- Настройки скрипта
local cfg = {
    enable_screenshots = true,
    preroll_start = 0.0,       -- смещение назад (сек) для точки и старта отрезка
    preroll_end = 0.0,         -- смещение назад (сек) для конца отрезка
    screenshot_on_end = false, -- делать ли скриншот при закрытии отрезка (иначе только на старте)
    override_dir = "",         -- опционально: своя базовая папка вместо папки видео
}

-- Идентификаторы хоткеев
local HK_ID_POINT   = "obs_markers_add_point"
local HK_ID_SEGMENT = "obs_markers_toggle_segment"
local hk_point_id   = obs.OBS_INVALID_HOTKEY_ID
local hk_segment_id = obs.OBS_INVALID_HOTKEY_ID

-- Состояние текущей записи
local state = {
    recording = false,
    paused = false,
    start_ns = 0,
    pause_start_ns = nil,
    paused_total_ns = 0,

    video_path = nil,
    video_dir = nil,
    video_name = nil,
    video_stem = nil,
    json_path = nil,
    ss_dir_name = nil,
    ss_dir_path = nil,
    created_at = nil,

    markers = {},
    open_segment_idx = nil,    -- индекс открытого отрезка в state.markers
    pending_screenshots = {},  -- очередь индексов маркеров, ожидающих скриншот
}

-- ============================================================================
-- Утилиты работы с путями, файлами и JSON
-- ============================================================================

local function is_windows()
    return package.config:sub(1, 1) == "\\"
end

local function normalize_sep(path)
    if not path then return "" end
    return path:gsub("\\", "/")
end

local function join_path(a, b)
    a = normalize_sep(a):gsub("/+$", "")
    b = normalize_sep(b):gsub("^/+", "")
    if a == "" then return b end
    if b == "" then return a end
    return a .. "/" .. b
end

local function split_path(full_path)
    local p = normalize_sep(full_path)
    local dir, filename = p:match("^(.*)/([^/]+)$")
    if not dir then
        dir = ""
        filename = p
    end
    local stem, ext = filename:match("^(.*)(%.[^%.]+)$")
    if not stem then
        stem = filename
        ext = ""
    end
    return dir, filename, stem, ext
end

local function ensure_dir(dir_path)
    if not dir_path or dir_path == "" then return false end
    if obs.os_mkdirs then
        obs.os_mkdirs(dir_path)
        return true
    end
    -- Фолбэк на случай нестандартной сборки
    if is_windows() then
        os.execute('mkdir "' .. dir_path:gsub("/", "\\") .. '" >nul 2>&1')
    else
        os.execute('mkdir -p "' .. dir_path .. '" >/dev/null 2>&1')
    end
    return true
end

local function move_file(src, dst)
    if not src or src == "" or not dst or dst == "" then return false end

    -- 1. Нативный UTF-8 rename из libobs
    if obs.os_rename and obs.os_rename(src, dst) == 0 then
        return true
    end

    -- 2. Если файлы на разных дисках: копируем и удаляем исходник
    if obs.os_copyfile and obs.os_copyfile(src, dst) == 0 then
        if obs.os_unlink then
            obs.os_unlink(src)
        else
            os.remove(src)
        end
        return true
    end

    -- 3. Фолбэк через стандартный Lua
    local ok = os.rename(src, dst)
    if ok then return true end

    local fin = io.open(src, "rb")
    if not fin then return false end
    local data = fin:read("*a")
    fin:close()

    local fout = io.open(dst, "wb")
    if not fout then return false end
    fout:write(data)
    fout:close()

    os.remove(src)
    return true
end

local function write_text_file(path, content)
    if obs.os_quick_write_utf8_file then
        local ok = obs.os_quick_write_utf8_file(path, content, #content, false)
        if ok then return true end
    end
    local f, err = io.open(path, "wb")
    if not f then
        obs.script_log(obs.LOG_ERROR, "[Markers] Не удалось записать файл: " .. tostring(path) .. " (" .. tostring(err) .. ")")
        return false
    end
    f:write(content)
    f:close()
    return true
end

local function json_escape(str)
    if str == nil then return "" end
    local s = tostring(str)
    s = s:gsub("\\", "\\\\")
    s = s:gsub('"', '\\"')
    s = s:gsub("\b", "\\b")
    s = s:gsub("\f", "\\f")
    s = s:gsub("\n", "\\n")
    s = s:gsub("\r", "\\r")
    s = s:gsub("\t", "\\t")
    return s
end

local function fmt_num(val)
    if val == nil then return "null" end
    -- Защита от русской локали Windows, где %.3f может дать запятую
    return string.format("%.3f", val):gsub(",", ".")
end

local function fmt_hms(sec)
    sec = math.max(0.0, sec or 0.0)
    local total = math.floor(sec + 0.5)
    local h = math.floor(total / 3600)
    local m = math.floor((total % 3600) / 60)
    local s = total % 60
    return string.format("%02d:%02d:%02d", h, m, s)
end

-- ============================================================================
-- Работа со временем и путём записи OBS
-- ============================================================================

local function get_recording_elapsed_sec()
    if not state.recording or state.start_ns == 0 then
        return 0.0
    end
    local ref_ns = state.paused and state.pause_start_ns or obs.os_gettime_ns()
    local elapsed_ns = (ref_ns - state.start_ns) - state.paused_total_ns
    if elapsed_ns < 0 then elapsed_ns = 0 end
    return elapsed_ns / 1e9
end

local function resolve_current_video_path()
    -- OBS 29+: наиболее надёжный способ
    if obs.obs_frontend_get_last_recording then
        local last_rec = obs.obs_frontend_get_last_recording()
        if last_rec and last_rec ~= "" then
            return last_rec
        end
    end

    -- Фолбэк через текущий output записи
    local output = obs.obs_frontend_get_current_record_output()
    if output ~= nil then
        local settings = obs.obs_output_get_settings(output)
        local path = obs.obs_data_get_string(settings, "path")
        if not path or path == "" then
            path = obs.obs_data_get_string(settings, "url")
        end
        obs.obs_data_release(settings)
        obs.obs_output_release(output)
        if path and path ~= "" then
            return path
        end
    end

    return nil
end

local function init_paths_if_needed()
    if state.json_path then return true end

    local vpath = resolve_current_video_path()
    if not vpath or vpath == "" then
        obs.script_log(obs.LOG_WARNING, "[Markers] Не удалось определить путь к файлу записи.")
        return false
    end

    local vdir, vname, vstem = split_path(vpath)
    local base_dir = (cfg.override_dir and cfg.override_dir ~= "") and cfg.override_dir or vdir

    state.video_path  = normalize_sep(vpath)
    state.video_dir   = base_dir
    state.video_name  = vname
    state.video_stem  = vstem
    state.json_path   = join_path(base_dir, vstem .. ".markers.json")
    state.ss_dir_name = "ss_" .. vstem
    state.ss_dir_path = join_path(base_dir, state.ss_dir_name)
    return true
end

-- ============================================================================
-- Сериализация и сохранение JSON
-- ============================================================================

local function save_markers_json()
    if not init_paths_if_needed() then return end

    local lines = {}
    table.insert(lines, "{")
    table.insert(lines, '  "version": 1,')
    table.insert(lines, '  "video_file": "' .. json_escape(state.video_name or "") .. '",')
    table.insert(lines, '  "screenshots_dir": "' .. json_escape(state.ss_dir_name or "") .. '",')
    table.insert(lines, '  "created_at": "' .. json_escape(state.created_at or "") .. '",')
    table.insert(lines, '  "markers": [')

    local count = #state.markers
    for i, m in ipairs(state.markers) do
        local comma = (i < count) and "," or ""
        table.insert(lines, "    {")
        table.insert(lines, '      "start_sec": ' .. fmt_num(m.start_sec) .. ",")
        table.insert(lines, '      "end_sec": ' .. fmt_num(m.end_sec) .. ",")
        table.insert(lines, '      "timestamp": "' .. json_escape(m.timestamp) .. '",')
        if m.end_timestamp then
            table.insert(lines, '      "end_timestamp": "' .. json_escape(m.end_timestamp) .. '",')
        else
            table.insert(lines, '      "end_timestamp": null,')
        end
        table.insert(lines, '      "kind": "' .. json_escape(m.kind) .. '",')
        table.insert(lines, '      "label": "' .. json_escape(m.label) .. '",')
        table.insert(lines, '      "screenshot_path": "' .. json_escape(m.screenshot_path or "") .. '"')
        table.insert(lines, "    }" .. comma)
    end

    table.insert(lines, "  ]")
    table.insert(lines, "}")

    ensure_dir(state.video_dir)
    write_text_file(state.json_path, table.concat(lines, "\n") .. "\n")
end

-- ============================================================================
-- Логика скриншотов и хоткеев
-- ============================================================================

local function request_screenshot_for_marker(marker_idx)
    if not cfg.enable_screenshots then return end
    if not obs.obs_frontend_take_screenshot then
        obs.script_log(obs.LOG_WARNING, "[Markers] obs_frontend_take_screenshot недоступна (нужен OBS 29+).")
        return
    end
    table.insert(state.pending_screenshots, marker_idx)
    obs.obs_frontend_take_screenshot()
end

local function handle_screenshot_taken()
    if #state.pending_screenshots == 0 then return end
    local marker_idx = table.remove(state.pending_screenshots, 1)
    local marker = state.markers[marker_idx]
    if not marker then return end

    if not init_paths_if_needed() then return end

    local src = obs.obs_frontend_get_last_screenshot and obs.obs_frontend_get_last_screenshot() or nil
    if not src or src == "" then
        obs.script_log(obs.LOG_WARNING, "[Markers] Не удалось получить путь последнего скриншота.")
        return
    end

    local _, _, _, ext = split_path(src)
    if ext == "" then ext = ".png" end

    ensure_dir(state.ss_dir_path)

    -- Имя файла: дата-время + индекс маркера для гарантии уникальности
    local stamp = os.date("%Y-%m-%d-%H-%M-%S")
    local ss_filename = string.format("%s_m%03d%s", stamp, marker_idx, ext)
    local dst = join_path(state.ss_dir_path, ss_filename)

    if move_file(src, dst) then
        -- Храним относительный путь от папки видео: ss_<video_stem>/<file>
        marker.screenshot_path = state.ss_dir_name .. "/" .. ss_filename
        save_markers_json()
        obs.script_log(obs.LOG_INFO, "[Markers] Скриншот сохранён: " .. marker.screenshot_path)
    else
        obs.script_log(obs.LOG_ERROR, "[Markers] Не удалось переместить скриншот: " .. src .. " -> " .. dst)
    end
end

local function on_hotkey_point(pressed)
    if not pressed then return end
    if not state.recording then
        obs.script_log(obs.LOG_INFO, "[Markers] Запись не активна — маркер не добавлен.")
        return
    end

    local raw_sec = get_recording_elapsed_sec()
    local start_sec = math.max(0.0, raw_sec - (cfg.preroll_start or 0.0))
    local idx = #state.markers + 1

    state.markers[idx] = {
        start_sec = start_sec,
        end_sec = nil,
        timestamp = fmt_hms(start_sec),
        end_timestamp = nil,
        kind = "point",
        label = string.format("Marker #%d", idx),
        screenshot_path = "",
    }

    save_markers_json()
    request_screenshot_for_marker(idx)
    obs.script_log(obs.LOG_INFO, string.format("[Markers] Точка #%d @ %s (%.2fs)", idx, fmt_hms(start_sec), start_sec))
end

local function on_hotkey_segment(pressed)
    if not pressed then return end
    if not state.recording then
        obs.script_log(obs.LOG_INFO, "[Markers] Запись не активна — отрезок не изменён.")
        return
    end

    local raw_sec = get_recording_elapsed_sec()

    if state.open_segment_idx == nil then
        -- Старт нового отрезка
        local start_sec = math.max(0.0, raw_sec - (cfg.preroll_start or 0.0))
        local idx = #state.markers + 1

        state.markers[idx] = {
            start_sec = start_sec,
            end_sec = nil,
            timestamp = fmt_hms(start_sec),
            end_timestamp = nil,
            kind = "segment",
            label = string.format("Segment #%d", idx),
            screenshot_path = "",
        }
        state.open_segment_idx = idx

        save_markers_json()
        request_screenshot_for_marker(idx)
        obs.script_log(obs.LOG_INFO, string.format("[Markers] Отрезок #%d СТАРТ @ %s", idx, fmt_hms(start_sec)))
    else
        -- Конец открытого отрезка
        local idx = state.open_segment_idx
        local seg = state.markers[idx]
        state.open_segment_idx = nil

        if seg then
            local end_sec = math.max(seg.start_sec, raw_sec - (cfg.preroll_end or 0.0))
            seg.end_sec = end_sec
            seg.end_timestamp = fmt_hms(end_sec)
            save_markers_json()
            if cfg.screenshot_on_end then
                request_screenshot_for_marker(idx)
            end
            obs.script_log(
                obs.LOG_INFO,
                string.format("[Markers] Отрезок #%d СТОП @ %s (длительность %.2fs)", idx, fmt_hms(end_sec), end_sec - seg.start_sec)
            )
        end
    end
end

-- ============================================================================
-- Обработка событий записи OBS
-- ============================================================================

local function reset_state()
    state.recording = false
    state.paused = false
    state.start_ns = 0
    state.pause_start_ns = nil
    state.paused_total_ns = 0

    state.video_path = nil
    state.video_dir = nil
    state.video_name = nil
    state.video_stem = nil
    state.json_path = nil
    state.ss_dir_name = nil
    state.ss_dir_path = nil
    state.created_at = nil

    state.markers = {}
    state.open_segment_idx = nil
    state.pending_screenshots = {}
end

local function on_frontend_event(event)
    if event == obs.OBS_FRONTEND_EVENT_RECORDING_STARTED then
        reset_state()
        state.recording = true
        state.start_ns = obs.os_gettime_ns()
        state.created_at = os.date("%Y-%m-%dT%H:%M:%S")
        init_paths_if_needed()
        obs.script_log(obs.LOG_INFO, "[Markers] Запись начата: " .. tostring(state.video_name or "ожидание пути"))

    elseif event == obs.OBS_FRONTEND_EVENT_RECORDING_PAUSED then
        if state.recording and not state.paused then
            state.paused = true
            state.pause_start_ns = obs.os_gettime_ns()
        end

    elseif event == obs.OBS_FRONTEND_EVENT_RECORDING_UNPAUSED then
        if state.recording and state.paused then
            local now_ns = obs.os_gettime_ns()
            if state.pause_start_ns then
                state.paused_total_ns = state.paused_total_ns + (now_ns - state.pause_start_ns)
            end
            state.pause_start_ns = nil
            state.paused = false
        end

    elseif event == obs.OBS_FRONTEND_EVENT_RECORDING_STOPPING
        or event == obs.OBS_FRONTEND_EVENT_RECORDING_STOPPED then
        if state.recording then
            -- Если остался незакрытый отрезок — закрываем временем остановки
            if state.open_segment_idx ~= nil then
                local seg = state.markers[state.open_segment_idx]
                if seg then
                    local end_sec = math.max(seg.start_sec, get_recording_elapsed_sec() - (cfg.preroll_end or 0.0))
                    seg.end_sec = end_sec
                    seg.end_timestamp = fmt_hms(end_sec)
                    obs.script_log(obs.LOG_INFO, "[Markers] Незакрытый отрезок автоматически закрыт при остановке записи.")
                end
                state.open_segment_idx = nil
            end

            if #state.markers > 0 then
                save_markers_json()
                obs.script_log(obs.LOG_INFO, "[Markers] Сохранено меток: " .. tostring(#state.markers))
            end
            state.recording = false
        end

    elseif event == obs.OBS_FRONTEND_EVENT_SCREENSHOT_TAKEN then
        handle_screenshot_taken()
    end
end

-- ============================================================================
-- Интерфейс скрипта OBS
-- ============================================================================

function script_description()
    return [[
<h3>Universal Video Markers & Screenshots</h3>
<p>Ставит таймкоды в <code>&lt;видео&gt;.markers.json</code> и сохраняет скриншоты в папку <code>ss_&lt;видео&gt;/</code>.</p>
<p><b>Горячие клавиши</b> назначаются в <i>Настройки → Горячие клавиши</i>:</p>
<ul>
  <li><b>Markers: Добавить точку</b> — одиночный маркер + скриншот.</li>
  <li><b>Markers: Отрезок (Старт / Стоп)</b> — 1-е нажатие ставит старт, 2-е закрывает конец отрезка.</li>
</ul>
<p>Учитывает паузы записи и переменный FPS (VFR). Требуется OBS 29.0+.</p>
]]
end

function script_defaults(settings)
    obs.obs_data_set_default_bool(settings, "enable_screenshots", true)
    obs.obs_data_set_default_double(settings, "preroll_start", 0.0)
    obs.obs_data_set_default_double(settings, "preroll_end", 0.0)
    obs.obs_data_set_default_bool(settings, "screenshot_on_end", false)
    obs.obs_data_set_default_string(settings, "override_dir", "")
end

function script_properties()
    local props = obs.obs_properties_create()

    obs.obs_properties_add_bool(
        props,
        "enable_screenshots",
        "Делать скриншот при установке маркера"
    )
    obs.obs_properties_add_float(
        props,
        "preroll_start",
        "Pre-roll для точки / старта отрезка (сек назад)",
        0.0, 60.0, 0.5
    )
    obs.obs_properties_add_float(
        props,
        "preroll_end",
        "Pre-roll для конца отрезка (сек назад)",
        0.0, 60.0, 0.5
    )
    obs.obs_properties_add_bool(
        props,
        "screenshot_on_end",
        "Перезаписывать скриншот при закрытии отрезка"
    )
    obs.obs_properties_add_path(
        props,
        "override_dir",
        "Своя папка для JSON и скриншотов (пусто = папка видео)",
        obs.OBS_PATH_DIRECTORY,
        "",
        nil
    )

    return props
end

function script_update(settings)
    cfg.enable_screenshots = obs.obs_data_get_bool(settings, "enable_screenshots")
    cfg.preroll_start      = obs.obs_data_get_double(settings, "preroll_start")
    cfg.preroll_end        = obs.obs_data_get_double(settings, "preroll_end")
    cfg.screenshot_on_end  = obs.obs_data_get_bool(settings, "screenshot_on_end")
    cfg.override_dir       = obs.obs_data_get_string(settings, "override_dir")
end

function script_load(settings)
    script_update(settings)

    hk_point_id = obs.obs_hotkey_register_frontend(
        HK_ID_POINT,
        "Markers: Добавить точку",
        on_hotkey_point
    )
    local hk_point_arr = obs.obs_data_get_array(settings, HK_ID_POINT)
    obs.obs_hotkey_load(hk_point_id, hk_point_arr)
    obs.obs_data_array_release(hk_point_arr)

    hk_segment_id = obs.obs_hotkey_register_frontend(
        HK_ID_SEGMENT,
        "Markers: Отрезок (Старт / Стоп)",
        on_hotkey_segment
    )
    local hk_segment_arr = obs.obs_data_get_array(settings, HK_ID_SEGMENT)
    obs.obs_hotkey_load(hk_segment_id, hk_segment_arr)
    obs.obs_data_array_release(hk_segment_arr)

    obs.obs_frontend_add_event_callback(on_frontend_event)
end

function script_save(settings)
    local hk_point_arr = obs.obs_hotkey_save(hk_point_id)
    obs.obs_data_set_array(settings, HK_ID_POINT, hk_point_arr)
    obs.obs_data_array_release(hk_point_arr)

    local hk_segment_arr = obs.obs_hotkey_save(hk_segment_id)
    obs.obs_data_set_array(settings, HK_ID_SEGMENT, hk_segment_arr)
    obs.obs_data_array_release(hk_segment_arr)
end

function script_unload()
    obs.obs_frontend_remove_event_callback(on_frontend_event)
end