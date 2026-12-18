import schedule
import time
import shutil
import os
import threading

# 2026-12-18：完成的上传请求立即删除失败时写这个后缀的标记，定时清理只删带标记的文件，
# 避免误删正在处理的活跃上传；删除仍失败时标记保留，下次零点继续重试。
DEFERRED_UPLOAD_MARKER_SUFFIX = ".cleanup"


def defer_upload_cleanup(file_path):
    marker_path = file_path + DEFERRED_UPLOAD_MARKER_SUFFIX
    with open(marker_path, "w", encoding="utf-8") as marker:
        marker.write("pending\n")


def _delete_path(file_path):
    if os.path.isfile(file_path) or os.path.islink(file_path):
        os.unlink(file_path)
    elif os.path.isdir(file_path):
        shutil.rmtree(file_path)


def _truncate_if_file(file_path):
    # 2026-12-18：仍删不掉的已释放上传先清空内容，避免积压文档占用磁盘
    try:
        if os.path.isfile(file_path):
            with open(file_path, 'wb'):
                pass
    except OSError:
        pass


def _cleanup_released_uploads():
    upload_dir = './textfileprocess'
    if not os.path.isdir(upload_dir):
        return
    suffix = DEFERRED_UPLOAD_MARKER_SUFFIX
    try:
        filenames = os.listdir(upload_dir)
    except OSError as e:
        print(f'Failed to list {upload_dir}. Reason: {e}')
        return
    for filename in filenames:
        if not filename.endswith(suffix):
            continue
        marker_path = os.path.join(upload_dir, filename)
        target_name = filename[:-len(suffix)]
        if target_name in ('', '.', '..'):
            try:
                os.unlink(marker_path)
            except Exception as e:
                print(f'Failed to delete {marker_path}. Reason: {e}')
            continue
        target_path = os.path.join(upload_dir, target_name)
        try:
            _delete_path(target_path)
            os.unlink(marker_path)
        except Exception as e:
            _truncate_if_file(target_path)
            print(f'Failed to delete {target_path}. Reason: {e}')


def clear_temp_dir():
    # 2026-12-18：./temp 仍整体清理；./textfileprocess 只清理已释放上传的标记文件
    temp_dir = './temp'
    if os.path.exists(temp_dir):
        try:
            filenames = os.listdir(temp_dir)
        except OSError as e:
            print(f'Failed to list {temp_dir}. Reason: {e}')
            filenames = []
        for filename in filenames:
            file_path = os.path.join(temp_dir, filename)
            try:
                _delete_path(file_path)
            except Exception as e:
                print(f'Failed to delete {file_path}. Reason: {e}')
    _cleanup_released_uploads()

# 安排清理任务每天零点执行
schedule.every().day.at("00:00").do(clear_temp_dir)

def run_schedule():
    schedule.every().day.at("00:00").do(clear_temp_dir)
    while True:
        try:
            schedule.run_pending()
        except Exception as e:
            # 2026-12-18：单个定时任务异常不应让清理线程退出
            print(f'Failed to run scheduled cleanup. Reason: {e}')
        time.sleep(1000)

def start_schedule_thread():
    # 创建一个新的线程来运行清理任务的计划
    schedule_thread = threading.Thread(target=run_schedule)
    # 设置为守护线程，这样当主线程退出时，它也会退出
    schedule_thread.daemon = True
    # 启动线程
    schedule_thread.start()
