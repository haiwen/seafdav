import hashlib
import base64
import pickle
import seahub.settings as seahub_settings
from seaserv import ccnet_api as api
from wsgidav.dc.seaf_utils import multi_tenancy_enabled
from wsgidav.dc import login_attempt, seahub_db
import wsgidav.util as util
from wsgidav.dc.base_dc import BaseDomainController
from sqlalchemy.sql import exists
# basic_auth_user, get_domain_realm, require_authentication
_logger = util.get_module_logger(__name__)

# the block size for the cipher object; must be 16, 24, or 32 for AES
BLOCK_SIZE = 32

PADDING = b'{'

# An encrypted block size must be a multiple of 16
pad = lambda s: s + (16 - len(s) % 16) * PADDING

# encrypt with AES, encode with base64
EncodeAES = lambda c, s: base64.b64encode(c.encrypt(pad(s)))


class SeafileDomainController(BaseDomainController):

    def __init__(self, wsgidav_app, config):
        self.session_cls = seahub_db.init_db_session_class()

    def __repr__(self):
        return self.__class__.__name__

    def supports_http_digest_auth(self):
        # We have access to a plaintext password (or stored hash)
        return True

    def get_domain_realm(self, inputURL, environ):
        return "Seafile Authentication"

    def require_authentication(self, realmname, environ):
        return True

    def isRealmUser(self, realmname, username, environ):
        return True

    def getRealmUserPassword(self, realmname, username, environ):
        """
        Not applicable to seafile.
        """
        return ""

    def basic_auth_user(self, realmname, username, password, environ):
        environ = environ if environ is not None else {}
        login_ip = login_attempt.get_login_ip(environ)
        if (
            login_attempt.get_login_failed_attempts(username, login_ip)
            >= seahub_settings.LOGIN_ATTEMPT_LIMIT
        ):
            environ["wsgidav.auth.login_attempt_retry_after"] = (
                seahub_settings.LOGIN_ATTEMPT_TIMEOUT
            )
            return False

        if self._basic_auth_user(realmname, username, password, environ):
            login_attempt.clear_login_failed_attempts(username, login_ip)
            return True

        seahub_db.record_login_failure(self.session_cls, username, environ)
        attempts = login_attempt.incr_login_failed_attempts(username, login_ip)
        if attempts >= seahub_settings.LOGIN_ATTEMPT_LIMIT:
            environ["wsgidav.auth.login_attempt_retry_after"] = (
                seahub_settings.LOGIN_ATTEMPT_TIMEOUT
            )
        return False

    def _basic_auth_user(self, realmname, username, password, environ):

        if "'" in username:
            return False

        try:
            ccnet_email = None
            session = None
            if self.session_cls:
                session = self.session_cls()

            # check if user exists
            # get user from ccnet db
            user = api.get_emailuser(username)
            if not user:
                # get user via contact_email or login_id
                if not session:
                    _logger.exception('Session is None')
                    return False

                profile_profile = seahub_db.Base.classes.profile_profile
                q = session.query(profile_profile.user).filter(
                    (profile_profile.contact_email == username) |
                    (profile_profile.login_id == username)
                )
                res = q.first()
                if not res:
                    return False

                ccnet_email = res[0]
                user = api.get_emailuser(ccnet_email)
                if not user:
                    return False

            ccnet_email = user.email

            # validate user
            enable_webdav_secret = False
            if hasattr(seahub_settings, 'ENABLE_WEBDAV_SECRET'):
                enable_webdav_secret = seahub_settings.ENABLE_WEBDAV_SECRET

            enable_two_factor_auth = False
            if session and enableTwoFactorAuth(session, ccnet_email):
                enable_two_factor_auth = True

            if enable_two_factor_auth:
                if not enable_webdav_secret:
                    _logger.warning("Two factor auth is enabled, no access to webdav.")
                    return False
                else:
                    if not validate_secret(session, ccnet_email, password):
                        return False
            else:
                if not enable_webdav_secret:
                    if api.validate_emailuser(ccnet_email, password) != 0:
                        return False
                else:
                    if api.validate_emailuser(ccnet_email, password) != 0 and \
                            not validate_secret(session, ccnet_email, password):
                        return False
        except Exception as e:
            _logger.exception('Failed to login: %s', e)
            return False
        finally:
            if session:
                session.close()

        if user.role == 'guest':
            environ['seafile.is_guest'] = True
        else:
            environ['seafile.is_guest'] = False

        if not user.is_active:
            _logger.warning('User %s is deactivated', username)
            return False

        if multi_tenancy_enabled():

            org_id = None
            try:
                orgs = api.get_orgs_by_user(ccnet_email)
                if orgs:
                    org_id = orgs[0].org_id
            except Exception as e:
                _logger.exception(e)
                return False

            if org_id is not None:
                if not self._is_org_active(org_id):
                    _logger.warning('User %s in org %s is deactivated', username, org_id)
                    return False

                environ['seafile.org_id'] = org_id

        environ["http_authenticator.username"] = ccnet_email

        return True

    def _is_org_active(self, org_id):
        """Return False only when the org is known to be deactivated.

        Orgs without a row in organizations_orgsettings are active, which is
        the same rule seahub's OrgSettings.get_is_active_by_org applies.
        """
        if not self.session_cls:
            return True

        session = None
        try:
            session = self.session_cls()
            orgsettings = seahub_db.Base.classes.organizations_orgsettings
            is_active = session.query(orgsettings.is_active).filter(
                orgsettings.org_id == org_id
            ).scalar()
        except Exception as e:
            _logger.exception('Failed to check status of org %s: %s', org_id, e)
            return False
        finally:
            if session:
                session.close()

        if is_active is None:
            return True

        return bool(is_active)


def validate_secret(session, ccnet_email, password):

    if not session:
        return False

    from Crypto.Cipher import AES
    secret = seahub_settings.SECRET_KEY[:BLOCK_SIZE]
    cipher = AES.new(secret.encode('utf8'), AES.MODE_ECB)
    encoded_str = 'aes$' + EncodeAES(cipher, password.encode('utf8')).decode('utf8')
    options_useroptions = seahub_db.Base.classes.options_useroptions
    q = session.query(options_useroptions.option_val)
    q = q.filter(options_useroptions.email == ccnet_email,
                 options_useroptions.option_key == 'webdav_secret')
    res = q.first()
    if not res:
        return False

    hashed_password = res[0]
    # use aes algorithm
    if hashed_password.startswith('aes$'):
        if encoded_str == hashed_password:
            return True
        return False

    # use sha1 algorithm
    strs = hashed_password.split('$')
    if len(strs) != 3:
        return False

    # sha1$QRle$5511a4e2efb7d12e1f64647f64c0c6e105d150ff
    algorithm, salt, hex_hash = strs

    return hashed_password == hash_password(password, salt, algorithm)


def hash_password(password, salt, algorithm='sha1'):

    digest = hashlib.pbkdf2_hmac(algorithm,
                                 password.encode(),
                                 salt.encode(),
                                 10000)
    hex_hash = digest.hex()

    # sha1$QRle$5511a4e2efb7d12e1f64647f64c0c6e105d150ff
    return "{}${}${}".format(algorithm, salt, hex_hash)


def enableTwoFactorAuth(session, email):

    enable_settings_via_web = True
    if hasattr(seahub_settings, 'ENABLE_SETTINGS_VIA_WEB'):
        enable_settings_via_web = seahub_settings.ENABLE_SETTINGS_VIA_WEB

    global_two_factor_auth = getattr(seahub_settings, 'ENABLE_TWO_FACTOR_AUTH', False)
    if enable_settings_via_web:
        constance_config = seahub_db.Base.classes.constance_config
        q = session.query(constance_config.value) \
                   .filter(constance_config.constance_key == 'ENABLE_TWO_FACTOR_AUTH')
        res = q.first()
        if res and res[0] is not None:
            global_two_factor_auth = pickle.loads(base64.b64decode(res[0]))

    if global_two_factor_auth:

        two_factor_staticdevice = seahub_db.Base.classes.two_factor_staticdevice
        two_factor_totpdevice = seahub_db.Base.classes.two_factor_totpdevice

        if session.query(exists().where(two_factor_staticdevice.user == email)).scalar() \
                or session.query(exists().where(two_factor_totpdevice.user == email)).scalar():
            return True

    return False
