"""各模块共用的异常。"""


class Refused(Exception):
    """违反本服务的限制，请求没有发出。"""
