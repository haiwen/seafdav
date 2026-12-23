#coding: UTF-8

from easywebdav3 import easywebdav
import os
import io
import posixpath
from seaserv import seafile_api

USER = os.environ.get('SEAFILE_TEST_USERNAME', 'test@example.com')
PASSWORD = os.environ.get('SEAFILE_TEST_PASSWORD', 'test')
BASE_PATH = os.environ.get('SEAFDAV_TEST_BASE_PATH', '').strip('/')

def get_webapi_client():
    apiclient = seafile_api.connect('http://127.0.0.1:8000', USER, PASSWORD)
    return apiclient

class SeafDavClient(object):
    """Wrapper around easywebdav to provide common operations on seafile webdav
    server.

    Davfs2 would be a better option, but it's not supported on travis ci.
    """
    server = '127.0.0.1'
    port = 8080
    user = USER
    password = PASSWORD

    def __init__(self, user=None, password=None):
        self.user = user or USER
        self.password = password or PASSWORD
        self._dav = easywebdav.Client(self.server, port=self.port,
                                       username=self.user,
                                       password=self.password,
                                       path=BASE_PATH or None)

    @staticmethod
    def _normalize_name(name):
        if not name:
            return name
        if name == '/' + BASE_PATH + '/':
            return '/'
        if BASE_PATH and name.startswith('/' + BASE_PATH + '/'):
            return name[len(BASE_PATH) + 1:]
        return name

    def list_repos(self):
        entries = self._dav.ls('/')
        return [e._replace(name=self._normalize_name(e.name))
                for e in entries if self._normalize_name(e.name) != '/']

    def repo_listdir(self, repo, path='/'):
        repo_name = repo.get('name')
        path = posixpath.join('/', repo_name, path.lstrip('/'))
        if not path.endswith('/'):
            path += '/'
        entries = [e._replace(name=self._normalize_name(e.name))
                   for e in self._dav.ls(path)]
        # the file entries list also contains the path iteself, we just filter it
        # out for convenience
        return [e for e in entries if e.name != path]

    def repo_mkdir(self, repo, parentdir, dirname, safe=False):
        repo_name = repo.get('name')
        fullpath = posixpath.join('/', repo_name, parentdir.lstrip('/'), dirname)
        self._dav.mkdir(fullpath, safe)

    def repo_getfile(self, repo, path):
        fobj = io.BytesIO()
        repo_name = repo.get('name')
        fullpath = posixpath.join('/', repo_name, path.lstrip('/'))
        self._dav.download(fullpath, fobj)
        return fobj.getvalue()

    def repo_uploadfile(self, repo, localpath_or_fileobj, path):
        repo_name = repo.get('name')
        fullpath = posixpath.join('/', repo_name, path.lstrip('/'))
        self._dav.upload(localpath_or_fileobj, fullpath)

    def repo_removedir(self, repo, path):
        repo_name = repo.get('name')
        fullpath = posixpath.join('/', repo_name, path.lstrip('/'))
        self._dav.rmdir(fullpath)

    def repo_removefile(self, repo, path):
        repo_name = repo.get('name')
        fullpath = posixpath.join('/', repo_name, path.lstrip('/'))
        self._dav.delete(fullpath)

    def repo_copy(self, src_repo, src_path, dst_repo, dst_path):
        src_name = src_repo.get('name')
        dst_name = dst_repo.get('name')
        src_fullpath = posixpath.join('/', src_name, src_path.lstrip('/'))
        dst_fullpath = posixpath.join('/', dst_name, dst_path.lstrip('/'))
        self._dav.copy(src_fullpath, dst_fullpath)

    def repo_move(self, src_repo, src_path, dst_repo, dst_path):
        src_name = src_repo.get('name')
        dst_name = dst_repo.get('name')
        src_fullpath = posixpath.join('/', src_name, src_path.lstrip('/'))
        dst_fullpath = posixpath.join('/', dst_name, dst_path.lstrip('/'))
        self._dav.move(src_fullpath, dst_fullpath)
