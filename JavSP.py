import os
import re
import sys
import json
import time
import logging
from shutil import copyfile
from typing import List

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

import colorama
import pretty_errors
from colorama import Fore, Style
from tqdm import tqdm


pretty_errors.configure(display_link=True)


from core.print import TqdmOut
from core.baidu_aip import aip_crop_poster


# 将StreamHandler的stream修改为TqdmOut，以与Tqdm协同工作
root_logger = logging.getLogger()
for handler in root_logger.handlers:
    if type(handler) == logging.StreamHandler:
        handler.stream = TqdmOut

logger = logging.getLogger('main')


from core.lib import mei_path
from core.nfo import write_nfo
from core.config import cfg, args
from core.file import *
from core.func import *
from core.image import *
from core.datatype import Movie, MovieInfo
from core.crawler import parallel_crawler
from core.merger import info_summary
from core.downloader import download_cover, download_backdrops
from core.organizer import stage, targets
from core.cache import Store, task_key
from core.statistics import report, record

from web import fanza_cover
from web.javdb_score import fetch_score_web
from web.translate import translate_movie_info

STATE_PATH = os.path.abspath('.javsp.sqlite3')


def import_crawlers(cfg):
    """按配置文件的抓取器顺序将该字段转换为抓取器的函数列表"""
    unknown_mods = []
    # 如果启用了tokyolib，将其插入到所有爬虫列表的最前面（仅提供标题和简介）
    use_tokyolib = cfg.Crawler.get('use_tokyolib', False)
    for typ, cfg_str in cfg.CrawlerSelect.items():
        mods = cfg_str.split(',')
        if use_tokyolib and 'tokyolib' not in mods:
            mods.insert(0, 'tokyolib')
        if 'airav' in mods:
            mods.sort(key=lambda x:x=='airav', reverse=cfg.Crawler.title__chinese_first)
        valid_mods = []
        for name in mods:
            try:
                import_name = 'web.' + name
                __import__(import_name)
                valid_mods.append(import_name)
            except ModuleNotFoundError:
                unknown_mods.append(name)
        cfg._sections['CrawlerSelect'][typ] = tuple(valid_mods)
    if unknown_mods:
        logger.warning('配置的抓取器无效: ' + ', '.join(unknown_mods))


def generate_names(movie: Movie):
    """按照模板生成相关文件的文件名"""
    info = movie.info
    # 准备用来填充命名模板的字典
    d = info.get_info_dic(cfg)
    if info.actress and len(info.actress) > cfg.NamingRule.max_actress_count:
        logging.debug('女优人数过多，按配置保留了其中的前n个: ' + ','.join(info.actress))
        actress = info.actress[:cfg.NamingRule.max_actress_count] + ['…']
    else:
        actress = info.actress
    d['actress'] = ','.join(actress) if actress else cfg.NamingRule.null_for_actress

    # 保存label供后面判断裁剪图片的方式使用
    setattr(info, 'label', d['label'].upper())
    # 处理字段：替换不能作为文件名的字符，移除首尾的空字符
    for k, v in d.items():
        d[k] = replace_illegal_chars(v.strip())

    # 生成nfo文件中的影片标题
    nfo_title = cfg.NamingRule.nfo_title.substitute(**d)
    setattr(info, 'nfo_title', nfo_title)
    
    # 使用字典填充模板，生成相关文件的路径（多分片影片要考虑CD-x部分）
    cdx = '' if len(movie.files) <= 1 else '-CD1'
    if hasattr(info, 'title_break'):
        title_break = info.title_break
    else:
        title_break = split_by_punc(d['title'])
    if hasattr(info, 'ori_title_break'):
        ori_title_break = info.ori_title_break
    else:
        ori_title_break = split_by_punc(d['rawtitle'])
    copyd = d.copy()
    copyd['num'] = copyd['num'] + movie.attr_str
    longest_ext = max((os.path.splitext(i)[1] for i in movie.files), key=len)
    for end in range(len(ori_title_break), 0, -1):
        copyd['rawtitle'] = replace_illegal_chars(''.join(ori_title_break[:end]).strip())
        for sub_end in range(len(title_break), 0, -1):
            copyd['title'] = replace_illegal_chars(''.join(title_break[:sub_end]).strip())
            # 如果不整理文件，则保存抓取的数据到当前目录
            if cfg.File.enable_file_move is False:
                save_dir = os.path.dirname(movie.files[0])
                filebasename = os.path.basename(movie.files[0])
                ext = os.path.splitext(filebasename)[1]
                basename = filebasename.replace(ext, '')
            else:
                save_dir = os.path.normpath(cfg.NamingRule.save_dir.substitute(copyd)).strip()
                basename = os.path.normpath(cfg.NamingRule.filename.substitute(copyd).strip())
            if 'universal' in cfg.NamingRule.media_servers:
                long_path = os.path.join(save_dir, basename+longest_ext)
            else:
                long_path = os.path.join(save_dir, f'{basename}{cdx}-fanart.jpg')
            remaining = get_remaining_path_len(os.path.abspath(long_path))
            if remaining > 0:
                movie.save_dir = save_dir
                movie.basename = basename
                if 'universal' in cfg.NamingRule.media_servers:
                    movie.nfo_file = os.path.join(save_dir, 'movie.nfo')
                    movie.fanart_file = os.path.join(save_dir, 'fanart.jpg')
                    movie.poster_file = os.path.join(save_dir, 'poster.jpg')
                else:
                    movie.nfo_file = os.path.join(save_dir, f'{basename}{cdx}.nfo')
                    movie.fanart_file = os.path.join(save_dir, f'{basename}{cdx}-fanart.jpg')
                    movie.poster_file = os.path.join(save_dir, f'{basename}{cdx}-poster.jpg')
                if d['title'] != copyd['title']:
                    logger.info(f"自动截短标题为:\n{copyd['title']}")
                if d['rawtitle'] != copyd['rawtitle']:
                    logger.info(f"自动截短原始标题为:\n{copyd['rawtitle']}")
                return
    else:
        # 以防万一，当整理路径非常深或者标题起始很长一段没有标点符号时，硬性截短生成的名称
        templates = cfg.NamingRule.save_dir.template + os.sep + cfg.NamingRule.filename.template
        copyd['title'] = copyd['title'][:remaining]
        copyd['rawtitle'] = copyd['rawtitle'][:remaining]
        if (copyd['title'] == '' and '$title' in templates) or (copyd['rawtitle'] == '' and '$rawtitle' in templates):
            logger.error("命名规则导致标题被截断至空，请增大'max_path_len'或减小'max_actress_count'配置项后重试")
            logger.debug((d, templates, cfg.NamingRule.max_path_len))
            return
        # 如果不整理文件，则保存抓取的数据到当前目录
        if cfg.File.enable_file_move is False:
            save_dir = os.path.dirname(movie.files[0])
            filebasename = os.path.basename(movie.files[0])
            ext = os.path.splitext(filebasename)[1]
            basename = filebasename.replace(ext, '')
        else:
            save_dir = os.path.normpath(cfg.NamingRule.save_dir.substitute(copyd)).strip()
            basename = os.path.normpath(cfg.NamingRule.filename.substitute(copyd)).strip()
        movie.save_dir = save_dir
        movie.basename = basename
        if 'universal' in cfg.NamingRule.media_servers:
            movie.nfo_file = os.path.join(save_dir, 'movie.nfo')
            movie.fanart_file = os.path.join(save_dir, 'fanart.jpg')
            movie.poster_file = os.path.join(save_dir, 'poster.jpg')
        else:
            movie.nfo_file = os.path.join(save_dir, f'{basename}{cdx}.nfo')
            movie.fanart_file = os.path.join(save_dir, f'{basename}{cdx}-fanart.jpg')
            movie.poster_file = os.path.join(save_dir, f'{basename}{cdx}-poster.jpg')
        if d['title'] != copyd['title']:
            logger.info(f"自动截短标题为:\n{copyd['title']}")
        if d['rawtitle'] != copyd['rawtitle']:
            logger.info(f"自动截短原始标题为:\n{copyd['rawtitle']}")


def postStep_videostation(movie: Movie):
    """使用群晖Video Station时，生成额外的影片poster、fanart文件"""
    fanart_ext = os.path.splitext(movie.fanart_file)[1]
    for video in movie.new_paths:
        file = os.path.join(movie.save_dir, os.path.basename(video))
        # 创建与影片同名的fanart
        samename_fanart = os.path.splitext(file)[0] + fanart_ext
        copyfile(movie.fanart_file, samename_fanart)
        # 将现有poster以新名字复制一份
        samename_poster = os.path.splitext(file)[0] + '.png'
        crop_poster(movie.poster_file, samename_poster)


def postStep_MultiMoviePoster(movie: Movie):
    """为多分片的影片创建额外的poster图片"""
    # Jellyfin将多分片影片视作CD1的附加部分，nfo文件名、fanart均使用的CD1的文件名，
    # 只有poster是为各个分片创建的
    # Jellyfin 10.8.9版本, 经测试分片可以自动使用poster.jpg，不必为每个分片创建单独的poster
    return
    for i, _ in enumerate(movie.files[1:], start=2):
        cdx_poster = os.path.join(movie.save_dir, f'{movie.basename}-CD{i}-poster.jpg')
        copyfile(movie.poster_file, cdx_poster)


def reviewMovieID(all_movies, root):
    """人工检查每一部影片的番号"""
    count = len(all_movies)
    logger.info('进入手动模式检查番号: ')
    for i, movie in enumerate(all_movies, start=1):
        id = repr(movie)[7:-2]
        print(f'[{i}/{count}]\t{Fore.LIGHTMAGENTA_EX}{id}{Style.RESET_ALL}, 对应文件:')
        relpaths = [os.path.relpath(i, root) for i in movie.files]
        print('\n'.join(['  '+i for i in relpaths]))
        s = input("回车确认当前番号，或直接输入更正后的番号（如'ABC-123'或'cid:sqte00300'）")
        if not s:
            logger.info(f"已确认影片番号: {','.join(relpaths)}: {id}")
        else:
            s = s.strip()
            s_lc = s.lower()
            if s_lc.startswith(('cid:', 'cid=')):
                new_movie = Movie(cid=s_lc[4:])
                new_movie.data_src = 'cid'
                new_movie.files = movie.files
            elif s_lc.startswith('fc2'):
                new_movie = Movie(s)
                new_movie.data_src = 'fc2'
                new_movie.files = movie.files
            else:
                new_movie = Movie(s)
                new_movie.data_src = 'normal'
                new_movie.files = movie.files
            all_movies[i-1] = new_movie
            new_id = repr(new_movie)[7:-2]
            logger.info(f"已更正影片番号: {','.join(relpaths)}: {id} -> {new_id}")
        print()


SUBTITLE_MARK_FILE = os.path.abspath(mei_path('image/sub_mark.png'))
UNCENSORED_MARK_FILE = os.path.abspath(mei_path('image/unc_mark.png'))
def crop_poster_wrapper(fanart_file, poster_file, method='normal', hard_sub=False, uncensored=False):
    """包装各种海报裁剪方法，提供统一的调用"""
    if method == 'baidu':
        try:
            aip_crop_poster(fanart_file, poster_file)
        except Exception as e:
            logger.debug('人脸识别失败，回退到常规裁剪方法')
            logger.debug(e, exc_info=True)
            crop_poster(fanart_file, poster_file)
    else:
        crop_poster(fanart_file, poster_file)
    if cfg.Picture.add_label_to_cover:
        if hard_sub == True:
            add_label_to_poster(poster_file, SUBTITLE_MARK_FILE, LabelPostion.BOTTOM_RIGHT)
        if uncensored == True:
            add_label_to_poster(poster_file, UNCENSORED_MARK_FILE, LabelPostion.BOTTOM_LEFT)


def _apply_javdb_score(movie: Movie, all_info):
    """优先保留 JavDB 抓取器评分，缺失时使用匿名网页补评分。"""
    existing = getattr(all_info.get('javdb'), 'score', None)
    try:
        valid = 0 < float(existing) <= 10
    except (TypeError, ValueError):
        valid = False
    if valid:
        movie.info.score = existing
        return

    dvdid = movie.dvdid or movie.info.dvdid or movie.cid
    try:
        score = fetch_score_web(dvdid)
    except Exception:
        logger.debug('%s: JavDB 匿名评分查询失败，保留合并评分', dvdid, exc_info=True)
        return
    if score is not None and score > 0:
        movie.info.score = '{:.2f}'.format(score * 2)
    else:
        logger.debug('%s: JavDB 匿名搜索无有效评分，保留合并评分', dvdid)


def RunNormalMode(all_movies):
    """普通整理模式"""
    store = None
    if not args.dry_run or os.path.isfile(STATE_PATH):
        store = Store(STATE_PATH, readonly=args.dry_run)
    if args.retry_failed and not store:
        return []

    def process_one_movie(movie):
        started = time.monotonic()
        key = None
        try:
            filenames = [os.path.split(i)[1] for i in movie.files]
            if store:
                key = task_key(movie, cfg.NamingRule.output_folder, cfg.File.enable_file_move)
                if not store.selected(key, args.resume, args.retry_failed):
                    logger.info('跳过: %s', filenames)
                    return None
                if not args.dry_run:
                    store.mark(key, 'running')
            logger.info('正在整理: ' + ', '.join(filenames))

            cover_cid = fanza_cover.cid_hint(movie)
            all_info = parallel_crawler(movie, store=store)
            fanza = fanza_cover.applicable(movie, all_info, cover_cid=cover_cid)
            if not all_info and not (fanza and set(cfg.Crawler.required_keys) == {'cover'}):
                raise Exception(f'为其配置的{len(cfg.CrawlerSelect[movie.data_src])}个抓取器均未获取到影片信息')

            has_required_keys = info_summary(movie, all_info, defer_cover=fanza)
            if not has_required_keys:
                raise Exception('必需字段缺失')
            official = None
            if fanza and 'cover' in cfg.Crawler.required_keys and not movie.info.cover:
                if args.dry_run:
                    # 预览只确认候选地址，不下载图片或暂存输出文件。
                    movie.info.cover = fanza_cover.find_cover(movie, all_info, fanza_cover.deadline(), cover_cid=cover_cid)
                    has_cover = bool(movie.info.cover)
                else:
                    official = fanza_cover.prepare_cover(movie, all_info, cover_cid=cover_cid)
                    has_cover = bool(official.data)
                if not has_cover:
                    raise Exception("必需字段缺失: 'cover'")

            _apply_javdb_score(movie, all_info)

            if cfg.Translate.engine:
                translate_movie_info(movie.info)

            movie.save_dir = None
            generate_names(movie)
            if not movie.save_dir:
                raise Exception('无法按命名规则生成目标文件夹')
            if args.dry_run:
                planned = list(targets(movie)) if cfg.File.enable_file_move else movie.files
                logger.info('预览 %s -> %s, NFO %s', filenames, planned, movie.nfo_file)
                return movie
            with stage(movie, cfg.File.enable_file_move):
                if fanza and official is None:
                    official = fanza_cover.prepare_cover(movie, all_info, cover_cid=cover_cid)
                big_covers = movie.info.big_covers if cfg.Picture.use_big_cover else None
                cover_dl = download_cover(movie.info.covers, movie.fanart_file, big_covers, official=official)
                if not cover_dl:
                    raise Exception('下载封面图片失败')
                cover, pic_path = cover_dl
                if cover != movie.info.cover:
                    movie.info.cover = cover
                if pic_path != movie.fanart_file:
                    movie.fanart_file = pic_path
                    actual_ext = os.path.splitext(pic_path)[1]
                    movie.poster_file = os.path.splitext(movie.poster_file)[0] + actual_ext

                if cfg.Picture.use_ai_crop and (
                        movie.info.uncensored or
                        movie.data_src == 'fc2' or
                        movie.info.label.upper() in cfg.Picture.use_ai_crop_labels or
                        (R'\d' in cfg.Picture.use_ai_crop_labels and re.match(r'(\d{6}[-_]\d{3})', movie.info.dvdid))):
                    method = cfg.Picture.ai_engine
                else:
                    method = 'normal'
                crop_poster_wrapper(movie.fanart_file, movie.poster_file, method, movie.hard_sub, movie.uncensored)

                if 'video_station' in cfg.NamingRule.media_servers:
                    postStep_videostation(movie)
                if len(movie.files) > 1 and 'universal' not in cfg.NamingRule.media_servers:
                    postStep_MultiMoviePoster(movie)

                write_nfo(movie.info, movie.nfo_file)

                # 下载剧照(backdrop)
                if cfg.Picture.download_backdrops and movie.info.preview_pics:
                    download_backdrops(movie)

            outputs = [movie.nfo_file, movie.poster_file, movie.fanart_file] + movie.new_paths
            store.mark(key, 'done', json.dumps(list(map(os.path.abspath, outputs))))
            record('影片', 'ok', started)
            logger.info('整理完成: %s', movie.save_dir)
            if cfg.Crawler.sleep_after_scraping > 0:
                time.sleep(cfg.Crawler.sleep_after_scraping)
            return movie
        except Exception as e:
            logger.debug(e, exc_info=True)
            filenames = [os.path.split(i)[1] for i in movie.files]
            logger.error(f'整理失败 [{", ".join(filenames)}]: {e}')
            record('影片', 'failed', started)
            if key and not args.dry_run:
                store.mark(key, 'failed', str(e))
            return None

    # 预先计算路径长度模式，避免并行时多线程竞争修改全局配置
    if cfg.NamingRule.calc_path_len_by_byte == 'auto' and all_movies:
        sample_path = os.path.dirname(all_movies[0].files[0])
        from core.file import is_remote_drive
        cfg.NamingRule.calc_path_len_by_byte = is_remote_drive(sample_path)

    parallel = cfg.Crawler.parallel_movies
    if parallel <= 1:
        # 逐个处理（保持原有进度条体验）
        outer_bar = tqdm(all_movies, desc='整理影片', ascii=True, leave=False)
        return_movies = []
        for movie in outer_bar:
            result = process_one_movie(movie)
            if result:
                return_movies.append(result)
        report()
        return return_movies
    else:
        # 并发处理
        from concurrent.futures import ThreadPoolExecutor, as_completed
        return_movies = []
        completed = 0
        total = len(all_movies)
        logger.info(f'并发处理影片: {parallel} 个线程, 共 {total} 部影片')
        with ThreadPoolExecutor(max_workers=parallel) as executor:
            future_to_movie = {executor.submit(process_one_movie, m): m for m in all_movies}
            for future in as_completed(future_to_movie):
                result = future.result()
                completed += 1
                if result:
                    return_movies.append(result)
                logger.info(f'进度: {completed}/{total}')
        report()
        return return_movies


def error_exit(success, err_info):
    """检查业务逻辑是否成功完成，如果失败则报错退出程序"""
    if not success:
        logger.error(err_info)
        sys_exit(1)


def sys_exit(code):
    # 脚本退出机制：检查是否需要关机 → 若不需要，检查是否需要保持当前窗口
    if args.shutdown:
        shutdown()
    elif not (args.auto_exit or cfg.Other.auto_exit):
        os.system('pause')
    # 最后传退出码退出
    sys.exit(code)

def only_fetch():
    # 1. 读取缓存文件
    movie_list: List[dict] = []
    movies: List[Movie] = []
    with open(args.data_cache_file, encoding='utf-8') as f:
        movie_list = json.load(f)
    # 2. 重新实例化Movie
    if len(movie_list) == 0:
        return 0
    for mov in movie_list:
        movie = Movie(mov['dvdid']) if mov['dvdid'] else Movie(cid=mov['cid'])
        for k, v in mov.items():
            setattr(movie, k, v)
        movies.append(movie)
    rmovies = RunNormalMode(movies)
    if args.dry_run:
        return 0
    # 保留未完成和已跳过的输入，避免下一轮重试丢失任务。
    done = {id(m) for m in rmovies}
    store_movies = []
    for m, original in zip(movies, movie_list):
        if id(m) in done:
            store_movies.append(dict(vars(m), info={'title': m.info.title}))
        else:
            store_movies.append(original)
    json_str = json.dumps(store_movies, ensure_ascii=False)
    # 打开文件进行写入
    with open(args.data_cache_file, 'w', encoding='utf-8') as file:
        file.write(json_str)  # 将数据写入文件
    return 0

if __name__ == "__main__":
    colorama.init(autoreset=True)
    # python版本检查
    import platform
    from packaging import version
    py_version_ok = version.parse(platform.python_version()) >= version.parse('3.8')
    error_exit(py_version_ok, '请使用3.8及以上版本的Python')
    # 检查更新
    version_info = 'JavSP ' + getattr(sys, 'javsp_version', '未知版本/从代码运行')
    logger.debug(version_info.center(60, '='))
    if not args.dry_run:
        check_update(cfg.Other.check_update, cfg.Other.auto_update)
    root = get_scan_dir(cfg.File.scan_dir)
    error_exit(root, '未选择要扫描的文件夹')
    # 导入抓取器，必须在chdir之前
    import_crawlers(cfg)
    root = os.path.abspath(root)
    os.chdir(root)

    if args.only_fetch == True:
        #仅刮削
        sys_exit(only_fetch())

    print(f'扫描影片文件...')
    recognized = scan_movies(root, args.only_scan, args.data_cache_file)
    movie_count = len(recognized)
    # 手动模式下先让用户处理无法识别番号的影片（无论是all还是failed）
    if args.manual:
        recognize_fail = get_failed_when_scan()
        fail_count = len(recognize_fail)
        if fail_count > 0:
            reviewMovieID(recognize_fail, root)
            movie_count += fail_count
    else:
        recognize_fail = []
    error_exit(movie_count, '未找到影片文件')
    logger.info(f'扫描影片文件：共找到 {movie_count} 部影片')
    if args.only_scan == True:
        #仅识别，不刮削
        sys_exit(0)

    if args.manual == 'all':
        reviewMovieID(recognized, root)
    RunNormalMode(recognized + recognize_fail)

    sys_exit(0)
