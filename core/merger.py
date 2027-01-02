import json
import logging
from typing import Dict

from core.config import cfg
from core.datatype import Movie, MovieInfo
from core.func import remove_trail_actor_in_title
from core.lib import mei_path

logger = logging.getLogger('main')

actressAliasMap = {}
if cfg.Crawler.unify_actress_name:
    actressAliasFilePath = mei_path("data/actress_alias.json")
    with open(actressAliasFilePath, "r", encoding="utf-8") as file:
        actressAliasMap = json.load(file)


def resolve_alias(name):
    """将别名解析为固定的名字"""
    for fixedName, aliases in actressAliasMap.items():
        if name in aliases:
            return fixedName
    return name  # 如果找不到别名对应的固定名字，则返回原名


def info_summary(movie: Movie, all_info: Dict[str, MovieInfo], *, defer_cover=False):
    """汇总多个来源的在线数据生成最终数据"""
    final_info = MovieInfo(movie)
    ########## 移除所有抓取器数据中，标题尾部的女优名 ##########
    if cfg.Crawler.title__remove_actor:
        for name, data in all_info.items():
            data.title = remove_trail_actor_in_title(data.title, data.actress)
    ########## 然后检查所有字段，如果某个字段还是默认值，则按照优先级选取数据 ##########
    # parser直接更新了all_info中的项目，而初始all_info是按照优先级生成的，已经符合配置的优先级顺序了
    # 按照优先级取出各个爬虫获取到的信息
    attrs = tuple(vars(final_info))
    covers, big_covers, preview_pics = [], [], []
    for name, data in all_info.items():
        absorbed = []
        # 遍历所有属性，如果某一属性当前值为空而爬取的数据中含有该属性，则采用爬虫的属性
        for attr in attrs:
            incoming = getattr(data, attr)
            current = getattr(final_info, attr)
            if attr == 'cover':
                if incoming and (incoming not in covers):
                    covers.append(incoming)
                    absorbed.append(attr)
            elif attr == 'big_cover':
                if incoming and (incoming not in big_covers):
                    big_covers.append(incoming)
                    absorbed.append(attr)
            elif attr == 'preview_pics':
                if incoming:
                    for pic in incoming:
                        if pic not in preview_pics:
                            preview_pics.append(pic)
                    absorbed.append(attr)
            elif attr == 'uncensored':
                if (current is None) and (incoming is not None):
                    setattr(final_info, attr, incoming)
                    absorbed.append(attr)
            else:
                if (not current) and (incoming):
                    setattr(final_info, attr, incoming)
                    absorbed.append(attr)
        if absorbed:
            logger.debug(f"从'{name}'中获取了字段: " + ' '.join(absorbed))
    # 字段优先级覆盖默认顺序，未指定或空值仍按原顺序回退。
    for field, sources in cfg.priorities.items():
        values = [getattr(all_info[name], field, None) for name in sources if name in all_info]
        values = [v for v in values if v]
        if field in ('cover', 'big_cover'):
            urls = covers if field == 'cover' else big_covers
            urls[:] = list(dict.fromkeys(values + urls))
        elif values and field in ('title', 'actress', 'plot', 'score', 'genre'):
            setattr(final_info, field, values[0])
    # 使用网站的番号作为番号
    if cfg.Crawler.respect_site_avid:
        id_weight = {}
        for name, data in all_info.items():
            if data.title:
                if movie.dvdid:
                    id_weight.setdefault(data.dvdid, []).append(name)
                else:
                    id_weight.setdefault(data.cid, []).append(name)
        # 根据权重选择最终番号
        if id_weight:
            id_weight = {k:v for k, v in sorted(id_weight.items(), key=lambda x:len(x[1]), reverse=True)}
            final_id = list(id_weight.keys())[0]
            if movie.dvdid:
                final_info.dvdid = final_id
            else:
                final_info.cid = final_id
    # javdb封面有水印，优先采用其他站点的封面
    javdb_cover = getattr(all_info.get('javdb'), 'cover', None)
    if javdb_cover is not None and javdb_cover in covers:
        if cfg.Crawler.ignore_javdb_cover == 'auto':
            # 如果有其他封面，完全移除javdb封面（避免并发下载时随机选中）
            other_covers = [c for c in covers if c != javdb_cover]
            if other_covers:
                covers.remove(javdb_cover)
            else:
                # 没有其他封面，保留javdb封面但移到末尾
                covers.remove(javdb_cover)
                covers.append(javdb_cover)
        elif cfg.getboolean('Crawler', 'ignore_javdb_cover'):
            covers.remove(javdb_cover)
    setattr(final_info, 'covers', covers)
    setattr(final_info, 'big_covers', big_covers)
    # 对cover和big_cover赋值，避免后续检查必须字段时出错
    if covers:
        final_info.cover = covers[0]
    if big_covers:
        final_info.big_cover = big_covers[0]
    # javdb剧照可能有水印，优先采用其他站点的剧照
    javdb_preview_pics = getattr(all_info.get('javdb'), 'preview_pics', None)
    if javdb_preview_pics and preview_pics:
        other_pics = [p for p in preview_pics if p not in javdb_preview_pics]
        if other_pics:
            # 有其他剧照，完全移除javdb剧照
            preview_pics = other_pics
        else:
            # 没有其他剧照，保留javdb剧照但移到末尾
            javdb_only = [p for p in preview_pics if p in javdb_preview_pics]
            non_javdb = [p for p in preview_pics if p not in javdb_preview_pics]
            preview_pics = non_javdb + javdb_only
    setattr(final_info, 'preview_pics', preview_pics if preview_pics else None)
    ########## 部分字段放在最后进行检查 ##########
    # 特殊的 genre
    final_info.genre = list(final_info.genre or [])
    if movie.hard_sub:
        final_info.genre.append('内嵌字幕')
    if movie.uncensored:
        final_info.genre.append('无码流出/破解')
    # title
    if cfg.Crawler.title__chinese_first and 'airav' in all_info:
        if all_info['airav'].title and final_info.title != all_info['airav'].title:
            final_info.ori_title = final_info.title

    # 女优别名固定
    if cfg.Crawler.unify_actress_name and bool(final_info.actress_pics):
        final_info.actress = [resolve_alias(i) for i in final_info.actress]
        if final_info.actress_pics:
            final_info.actress_pics = {
                resolve_alias(key): value for key, value in final_info.actress_pics.items()
            }

    # 检查是否所有必需的字段都已经获得了值
    for attr in cfg.Crawler.required_keys:
        if attr == 'cover' and defer_cover:
            continue  # 封面专用来源在合并之后校验；其他必需字段仍必须齐全
        if not getattr(final_info, attr, None):
            logger.error(f"所有抓取器均未获取到字段: '{attr}'，抓取失败")
            return False
    # 必需字段均已获得了值：将最终的数据附加到movie
    movie.info = final_info
    return True
