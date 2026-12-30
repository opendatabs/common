import io
import requests
import os
import json
import ftplib
import time
import urllib3
import ssl
import pandas as pd
import fnmatch
import logging
import dateutil
import smtplib
from more_itertools import chunked
from zoneinfo import ZoneInfo

from common import change_tracking
from common.retry import retry
from email.mime.text import MIMEText
from email.mime.image import MIMEImage
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
import re
from pyproj import Transformer

load_dotenv()
ODS_API_KEY = os.getenv('ODS_API_KEY')
EMAIL_RECEIVERS = json.loads(os.getenv('EMAIL_RECEIVERS', '[]'))
EMAIL_SERVER = os.getenv('EMAIL_SERVER')
EMAIL = os.getenv('EMAIL')
FTP_SERVER = os.getenv('FTP_SERVER')
FTP_USER = os.getenv('FTP_USER')
FTP_PASS = os.getenv('FTP_PASS')
API_KEY_MAPBS = os.getenv('API_KEY_MAPBS')


weekdays_german = ['Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag']
http_errors_to_handle = ConnectionResetError, urllib3.exceptions.MaxRetryError, requests.exceptions.ProxyError, requests.exceptions.HTTPError, ssl.SSLCertVerificationError
ftp_errors_to_handle = ftplib.error_temp, ftplib.error_perm, BrokenPipeError, ConnectionResetError, ConnectionRefusedError, EOFError, FileNotFoundError


@retry(http_errors_to_handle, tries=6, delay=5, backoff=1)
def requests_get(*args, **kwargs):
    r = requests.get(*args, **kwargs)
    r.raise_for_status()
    return r


@retry(http_errors_to_handle, tries=6, delay=5, backoff=1)
def requests_post(*args, **kwargs):
    r = requests.post(*args, **kwargs)
    r.raise_for_status()
    return r


@retry(http_errors_to_handle, tries=6, delay=5, backoff=1)
def requests_patch(*args, **kwargs):
    r = requests.patch(*args, **kwargs)
    r.raise_for_status()
    return r


@retry(http_errors_to_handle, tries=6, delay=5, backoff=1)
def requests_put(*args, **kwargs):
    r = requests.put(*args, **kwargs)
    r.raise_for_status()
    return r


@retry(http_errors_to_handle, tries=6, delay=5, backoff=1)
def requests_delete(*args, **kwargs):
    r = requests.delete(*args, **kwargs)
    r.raise_for_status()
    return r


# Upload file to FTP Server
# Retry with some delay in between if any explicitly defined error is raised
@retry(ftp_errors_to_handle, tries=6, delay=10, backoff=1)
def upload_ftp(filename, server=FTP_SERVER, user=FTP_USER, 
               password=FTP_PASS, remote_path=''):
    logging.info("Uploading " + filename + " to FTP server directory " + remote_path + '...')
    # change to desired directory first
    curr_dir = os.getcwd()
    rel_path, filename_no_path = os.path.split(filename)
    if rel_path != '':
        os.chdir(rel_path)
    ftp = ftplib.FTP(server)
    ftp.login(user, password)
    ftp.cwd(remote_path)
    with open(filename_no_path, 'rb') as f:
        ftp.storbinary('STOR %s' % filename_no_path, f)
    ftp.quit()
    os.chdir(curr_dir)
    return

# TODO: TEST THIS
# Delete file from FTP Server
# Retry with some delay in between if any explicitly defined error is raised
@retry(ftp_errors_to_handle, tries=6, delay=10, backoff=1)
def delete_ftp(filename, server, user, password, remote_path):
    logging.info("Deleting " + filename + " from FTP server directory " + remote_path + '...')
    ftp = ftplib.FTP(server)
    ftp.login(user, password)
    ftp.cwd(remote_path)
    ftp.delete(filename)
    ftp.quit()
    return


# TODO: TEST THIS
# Delete every file from a directory on an FTP server
# Retry with some delay in between if any explicitly defined error is raised
@retry(ftp_errors_to_handle, tries=6, delay=10, backoff=1)
def delete_dir_content_ftp(server, user, password, remote_path):
    logging.info("Deleting all files from FTP server directory " + remote_path + '...')
    ftp = ftplib.FTP(server)
    ftp.login(user, password)
    ftp.cwd(remote_path)
    files = ftp.nlst()
    for file in files:
        ftp.delete(file)
    ftp.quit()
    return


# todo: Refactor this into two methods, one for listing only, one for file downloading - this is a mess
# Download files from FTP server
# Retry with some delay in between if any explicitly defined error is raised
@retry(ftp_errors_to_handle, tries=6, delay=10, backoff=1)
def download_ftp(files: list, server: str, user: str, password: str, remote_path: str, local_path: str, pattern: str, list_only=False) -> list:
    logging.info(f'Connecting to FTP Server "{server}" using user "{user}" in path "{remote_path}" to download file(s) "{files}" or pattern "{pattern}" to local path "{local_path}"...')
    ftp = ftplib.FTP(server, user, password)
    ftp.cwd(remote_path)
    remote_files = []
    extended_list = False
    if len(files) > 0:
        remote_files = files
    elif len(pattern) > 0:
        logging.info(f'Filtering list of files using pattern "{pattern}"...')
        # remote_files = fnmatch.filter(ftp.nlst(), pattern)
        ftp_dir_details = ftp.mlsd()
        remote_files = [i for i in (list(ftp_dir_details)) if fnmatch.fnmatch(i[0], pattern)]
        extended_list = True
    files = []
    if list_only:
        logging.info(f'No download required, just file listing...')
    for remote_file in remote_files:
        local_file_name = os.path.join(local_path, remote_file[0] if extended_list else remote_file)
        remote_file_name = remote_file[0] if extended_list else remote_file
        obj = {'remote_file': remote_file_name, 'remote_path': remote_path, 'local_file': local_file_name}
        if extended_list:
            modified = dateutil.parser.parse(remote_file[1]['modify']).astimezone(ZoneInfo('Europe/Zurich')).isoformat()
            obj['modified_remote'] = modified
        files.append(obj)
        if not list_only:
            logging.info(f'FTP downloading file {local_file_name}...')
            with open(local_file_name, 'wb') as f:
                ftp.retrbinary(f"RETR {remote_file_name}", f.write)
    ftp.quit()
    return files


@retry(ftp_errors_to_handle, tries=6, delay=2, backoff=1)
def ensure_ftp_dir(server, user, password, folder):
    logging.info(f'Connecting to FTP server {server} to make sure folder {folder} exists...')
    ftp = ftplib.FTP(server, user, password)
    try:
        ftp.mkd(folder)
    except ftplib.all_errors as e:
        if str(e).split(None, 1)[1] == "Can't create directory: File exists":
            logging.info(f'Folder (or file with same name) exists already, doing nothing. ')
        else:
            raise e
    finally:
        ftp.quit()


# Tell Opendatasoft to (re-)publish datasets
# How to get the dataset_uid from ODS:
# curl --proxy https://USER:PASSWORD@PROXYSERVER:PORT -i https://data.bs.ch/api/automation/v1.0/datasets/?dataset_id='100001' -u username@bs.ch:password123
# Or without proxy via terminal:
# curl -i "https://data.bs.ch/api/automation/v1.0/datasets/?dataset_id="100001" -u username@bs.ch:password123

# Retry with some delay in between if any explicitly defined error is raised
@retry(http_errors_to_handle, tries=6, delay=60, backoff=1)
def publish_ods_dataset(dataset_uid, unpublish_first=False):
    logging.info("Telling OpenDataSoft to reload dataset " + dataset_uid + '...')
    if unpublish_first:
        logging.info('Unpublishing dataset first...')
        unpublish_ods_dataset(dataset_uid)
        while not is_unpublished(dataset_uid):
            logging.info('Waiting 10 seconds before checking if dataset is unpublished...')
            time.sleep(10)
    response = requests_post(f'https://data.bs.ch/api/automation/v1.0/datasets/{dataset_uid}/publish',
                             headers={'Authorization': f'apikey {ODS_API_KEY}'})

    if not response.ok:
        raise_response_error(response)

        # Received http error 400:
        # Error message: {
        #   "status_code": 400,
        #   "message": "Invalid precondition, dataset status is 'queued' but must be one of 'idle, error, limit_reached'",
        #   "raw_params": {
        #     "authorized_origin_status": "idle, error, limit_reached",
        #     "current_status": "queued"
        #   },
        #   "raw_message": "Invalid precondition, dataset status is '{current_status}' but must be one of '{authorized_origin_status}'",
        #   "error_key": "InvalidDatasetStatusPreconditionException"
        # }


def unpublish_ods_dataset(dataset_uid):
    logging.info("Telling OpenDataSoft to unpublish dataset " + dataset_uid + '...')
    response = requests_post(f'https://data.bs.ch/api/automation/v1.0/datasets/{dataset_uid}/unpublish',
                             headers={'Authorization': f'apikey {ODS_API_KEY}'})
    if not response.ok:
        raise_response_error(response)


def is_unpublished(dataset_uid):
    logging.info("Checking if dataset " + dataset_uid + ' is unpublished...')
    published, status, _ = get_dataset_status(dataset_uid)
    return not published and status == 'idle'


def get_dataset_status(dataset_uid):
    logging.info("Getting status of dataset " + dataset_uid + '...')
    response = requests_get(f'https://data.bs.ch/api/automation/v1.0/datasets/{dataset_uid}/status',
                            headers={'Authorization': f'apikey {ODS_API_KEY}'})
    if not response.ok:
        raise_response_error(response)
    return response.json()['is_published'], response.json()['status'], response.json()['since']


def publish_ods_dataset_by_id(dataset_id: str, unpublish_first=False):
    dataset_uid = get_ods_uid_by_id(dataset_id)
    publish_ods_dataset(dataset_uid, unpublish_first=unpublish_first)


def unpublish_ods_dataset_by_id(dataset_id: str):
    dataset_uid = get_ods_uid_by_id(dataset_id)
    unpublish_ods_dataset(dataset_uid)


def ods_set_general_access_policy(dataset_id: str, access_should_be_restricted: bool, do_publish=True):
    dataset_uid = get_ods_uid_by_id(dataset_id)
    logging.info(f'Getting General Access Policy before setting it...')
    url = f'https://data.bs.ch/api/automation/v1.0/datasets/{dataset_uid}/'
    r = requests_get(url=url, headers={'Authorization': f'apikey {ODS_API_KEY}'})
    r.raise_for_status()
    is_currently_restricted = r.json()['is_restricted']
    do_change_policy = is_currently_restricted != access_should_be_restricted
    logging.info(f'Current access policy: {is_currently_restricted}. Do we have to change that? {do_change_policy}.')
    if do_change_policy:
        logging.info(f'Setting General Access Policy to is_restricted={access_should_be_restricted}...')
        r = requests_put(url=url, data={'is_restricted': access_should_be_restricted}, headers={'Authorization': f'apikey {ODS_API_KEY}'})
        r.raise_for_status()
        if do_publish:
            logging.info(f'Publishing dataset...')
            publish_ods_dataset(dataset_uid)
    return do_change_policy, r


def raise_response_error(response):
    logging.info(f'Received http error {response.status_code}:')
    logging.info(f'Error message: {response.text}')
    r_json = response.json()
    error_key = r_json['error_key']
    status_code = r_json['status_code']
    if status_code == 400 and error_key == 'InvalidDatasetStatusPreconditionException':
        logging.info(f'ODS returned status 400 and error_key "{error_key}", we raise the error now.')
    response.raise_for_status()


def get_ods_uid_by_id(ods_id):
    logging.info(f'Retrieving ods uid for ods id {ods_id}...')
    params = {'dataset_id': ods_id}
    response = requests_get(url=f'https://data.bs.ch/api/automation/v1.0/datasets/', params=params,
                            headers={'Authorization': f'apikey {ODS_API_KEY}'})
    return response.json()['results'][0]['uid']


def get_ods_dataset_ids(include_restricted=True) -> list[str]:
    """
    Get the sorted ids of all datasets in ODS.

    Args:
        include_restricted (bool): If False, datasets with restricted access are left out.
    """
    dataset_ids = []
    url = 'https://data.bs.ch/api/automation/v1.0/datasets/?limit=100'
    while url:
        page = requests_get(url=url, headers={'Authorization': f'apikey {ODS_API_KEY}'}).json()
        dataset_ids += [d['dataset_id'] for d in page['results'] if include_restricted or not d['is_restricted']]
        url = page.get('next')
    logging.info(f'Retrieved {len(dataset_ids)} dataset ids from ODS.')
    return sorted(dataset_ids)


def wait_until_ods_idle(dataset_uid: str) -> None:
    """
    Wait until the dataset is idle, checking every 3 seconds without a time limit.

    Raises:
        RuntimeError: If the dataset is in an error state.
    """
    while True:
        _, status, _ = get_dataset_status(dataset_uid)
        if status == 'idle':
            return
        if status == 'error':
            raise RuntimeError(f'Dataset {dataset_uid} is in an error state.')
        time.sleep(3)


def _get_ods_metadata_url(dataset_uid: str, template: str = None, field: str = None) -> str:
    if field is not None and template is None:
        raise ValueError('If field is provided, template must also be provided.')
    url = f'https://data.bs.ch/api/automation/v1.0/datasets/{dataset_uid}/metadata/'
    if template is not None:
        url += f'{template}/'
    if field is not None:
        url += f'{field}/'
    return url


def get_ods_metadata(dataset_uid: str, template: str = None, field: str = None) -> dict:
    """
    Get the metadata of a dataset.

    Args:
        dataset_uid (str): The uid of the dataset.
        template (str): Only get this metadata template, e.g. 'default' or 'dcat'.
        field (str): Only get this field of the template, e.g. 'title'. Requires template.
    """
    url = _get_ods_metadata_url(dataset_uid, template, field)
    metadata = requests_get(url=url, headers={'Authorization': f'apikey {ODS_API_KEY}'}).json()
    logging.info(f'Retrieved metadata of dataset {dataset_uid}.')
    return metadata


def set_ods_metadata(dataset_uid: str, payload: dict, template: str = None, field: str = None) -> None:
    """
    Wait until the dataset is idle, then replace its metadata. Does not publish the dataset.

    The payload replaces everything at the given level (all metadata, one template or one field). To change only some
    values, get the metadata at the same level first, modify it, and pass the complete object.

    Args:
        dataset_uid (str): The uid of the dataset.
        payload (dict): The new metadata, in the structure returned by get_ods_metadata at the same level.
        template (str): Only set this metadata template, e.g. 'default' or 'dcat'.
        field (str): Only set this field of the template, e.g. 'title'. Requires template.

    Raises:
        RuntimeError: If the dataset is in an error state. Nothing is written in this case.
    """
    url = _get_ods_metadata_url(dataset_uid, template, field)
    wait_until_ods_idle(dataset_uid)
    requests_put(url=url, json=payload, headers={'Authorization': f'apikey {ODS_API_KEY}'})
    logging.info(f'Updated metadata of dataset {dataset_uid}.')


def get_ods_export(dataset_id: str, file_format: str, **params) -> requests.Response:
    """
    Download all records of a dataset using the export endpoint of the Explore API.

    Args:
        dataset_id (str): The id of the dataset, e.g. '100055'.
        file_format (str): The export format, e.g. 'csv' or 'json'.
        **params: Query parameters of the export endpoint, e.g. select='dataset_id' or delimiter=';'.
    """
    url = f'https://data.bs.ch/api/explore/v2.1/catalog/datasets/{dataset_id}/exports/{file_format}'
    r = requests_get(url=url, params=params, headers={'Authorization': f'apikey {ODS_API_KEY}'})
    logging.info(f'Downloaded {file_format} export of dataset {dataset_id}.')
    return r


@retry(http_errors_to_handle, tries=6, delay=5, backoff=1)
def pandas_read_csv(*args, **kwargs):
    return pd.read_csv(*args, **kwargs)


def is_embargo_over(data_file_path, embargo_file_path=None) -> bool:
    if embargo_file_path is None:
        embargo_file_path = os.path.splitext(data_file_path)[0] + '_embargo.txt'
    with open(embargo_file_path, 'r') as f:
        embargo_datetime_str = f.readline()
        logging.info(f'Read string {embargo_datetime_str} from file {embargo_file_path}')
    embargo_datetime = datetime.fromisoformat(embargo_datetime_str)
    if embargo_datetime.tzinfo is None:
        logging.info(f'Datetime string is not timezone aware ("naive"), adding timezone info "Europe/Zurich"...')
        embargo_datetime = embargo_datetime.replace(tzinfo=ZoneInfo('Europe/Zurich'))
    now_in_switzerland = datetime.now(timezone.utc).astimezone(ZoneInfo('Europe/Zurich'))
    embargo_over = now_in_switzerland > embargo_datetime
    logging.info(f'Embargo over: {embargo_over}')
    return embargo_over


def ods_realtime_push_complete_update(df_old, df_new, id_columns, url, columns_to_compare=None, push_key=''):
    ods_realtime_push_new_entries(df_old, df_new, id_columns, url, push_key)
    # TODO: Find out why this does not work as expected (405 Method Not Allowed)
    # ods_realtime_push_delete_entries(df_old, df_new, id_columns, url, push_key)
    ods_realtime_push_modified_entries(df_old, df_new, id_columns, url, columns_to_compare, push_key)


def ods_realtime_push_new_entries(df_old, df_new, id_columns, url, push_key=''):
    new_rows = change_tracking.find_new_rows(df_old, df_new, id_columns)
    new_rows = new_rows.reset_index(drop=True)
    batched_ods_realtime_push(new_rows, url, push_key)


def ods_realtime_push_delete_entries(df_old, df_new, id_columns, url, push_key=''):
    deleted_rows = change_tracking.find_deleted_rows(df_new, df_old, id_columns)
    deleted_rows = deleted_rows.reset_index(drop=True)
    batched_ods_realtime_push(deleted_rows, url, push_key, delete=True)


def ods_realtime_push_modified_entries(df_old, df_new, id_columns, url, columns_to_compare=None, push_key=''):
    _, updated_rows = change_tracking.find_modified_rows(df_old, df_new, id_columns, columns_to_compare)
    updated_rows = updated_rows.reset_index(drop=True)
    batched_ods_realtime_push(updated_rows, url, push_key)


def batched_ods_realtime_push(df, url, push_key='', chunk_size=1000, delete=False):
    logging.info(f'Pushing a dataframe in chunks of size {chunk_size} to ods...')
    df_chunks = chunked(df.index, chunk_size)
    for df_chunk_indexes in df_chunks:
        logging.info(f'Submitting a data chunk to ODS...')
        df_chunk = df.iloc[df_chunk_indexes]
        ods_realtime_push_df(df_chunk, url, push_key, delete=delete)


def ods_realtime_push_df(df, url, push_key='', delete=False):
    if not push_key:
        t = url.partition('?pushkey=')
        url = t[0]
        push_key = t[2]
    # Create delete url if delete is True:
    # https://userguide.opendatasoft.com/l/en/article/fqwi39mrdu-keeping-data-up-to-date#deleting_data_using_the_record_id
    if delete:
        url = url.rsplit('push', 1)[0] + 'delete'
    row_count = len(df)
    if row_count == 0:
        logging.info(f"No rows to {'delete' if delete else 'push'} to ODS... ")
    else:
        logging.info(f"{'Deleting' if delete else 'Pushing'} {row_count} rows to ODS realtime API...")
        payload = df.to_json(orient="records")
        # logging.info(f'Pushing the following data to ODS: {json.dumps(json.loads(payload), indent=4)}')
        # use data=payload here because payload is a string. If it was an object, we'd have to use json=payload.
        if delete:
            r = requests_delete(url=url, data=payload, params={'pushkey': push_key})
        else:
            r = requests_post(url=url, data=payload, params={'pushkey': push_key})
        r.raise_for_status()
        return r


def collapse_multilevel_column_names(df: pd.DataFrame, sep='_'):
    # Replace the 2-level column names with a string that concatenates both strings
    df.columns = [sep.join(str(c) for c in col) for col in df.columns.values]
    return df


# copied from: https://towardsdatascience.com/automate-email-with-python-1e755d9c6276
def email_message(subject="Python Notification", text="", img=None, attachment=None):
    # build message contents
    msg = MIMEMultipart()
    msg['Subject'] = f"[Automated Message] {subject}"  # add in the subject
    # msg.attach(MIMEText(text))  # add text contents
    msg.attach(MIMEText(text, 'plain', 'utf-8'))  # add plain text contents

    # check if we have anything given in the img parameter
    if img is not None:
        # if we do, we want to iterate through the images, so let's check that
        # what we have is actually a list
        if type(img) is not list:
            img = [img]  # if it isn't a list, make it one
        # now iterate through our list
        for one_img in img:
            img_data = open(one_img, 'rb').read()  # read the image binary data
            # attach the image data to MIMEMultipart using MIMEImage, we add
            # the given filename use os.basename
            msg.attach(MIMEImage(img_data, name=os.path.basename(one_img)))

    # we do the same for attachments as we did for images
    if attachment is not None:
        if type(attachment) is not list:
            attachment = [attachment]  # if it isn't a list, make it one

        for one_attachment in attachment:
            with open(one_attachment, 'rb') as f:
                # read in the attachment using MIMEApplication
                file = MIMEApplication(
                    f.read(),
                    name=os.path.basename(one_attachment)
                )
            # here we edit the attached file metadata
            file['Content-Disposition'] = f'attachment; filename="{os.path.basename(one_attachment)}"'
            msg.attach(file)  # finally, add the attachment to our message object
    return msg


@retry(ftp_errors_to_handle, tries=6, delay=10, backoff=1)
def rename_ftp(from_name, to_name, server, user, password):
    file = os.path.basename(from_name)
    folder = os.path.dirname(from_name)
    ftp = ftplib.FTP(server, user, password)
    logging.info(f'Changing to remote dir {folder}...')
    ftp.cwd(folder)
    logging.info('Searching for file to rename or move...')
    moved = False
    for remote_file, facts in ftp.mlsd():
        if file == remote_file:
            logging.info(f'Moving file to {to_name}...')
            ftp.rename(file, to_name)
            moved = True
            break
    ftp.quit()
    if not moved:
        logging.error(f'File to rename on FTP not found: {file}...')
        raise FileNotFoundError(file)


def list_directories(folder_path, list_txt_path, ignore_list=None):
    if ignore_list is None:
        ignore_list = []
    directories = [f for f in os.listdir(folder_path) if os.path.isdir(os.path.join(folder_path, f))]
    with open(list_txt_path, 'w') as file:
        for item in directories:
            file.write(item + '\n')
    directories_list = [x for x in directories if x not in ignore_list]  # List folders that should be ignored here
    directories_list.sort()
    return directories_list


def list_files(folder_path, list_txt_path, ignore_list=None, recursive=False):
    if ignore_list is None:
        ignore_list = []
    files = []
    if recursive:
        for root, directories, filenames in os.walk(folder_path):
            for filename in filenames:
                files.append(os.path.join(root, filename))
    else:
        files = [os.path.join(folder_path, f) for f in os.listdir(folder_path) if os.path.isfile(os.path.join(folder_path, f))]
    with open(list_txt_path, 'w') as file:
        for item in files:
            file.write(item + '\n')
    files_list = [x for x in files if x not in ignore_list]  # List files that should be ignored here
    files_list.sort()
    return files_list


def get_text_from_url(url):
    req = requests_get(url)
    req.raise_for_status()
    return io.StringIO(req.text)


def send_email(msg):
    # initialize connection to email server
    host = EMAIL_SERVER
    smtp = smtplib.SMTP(host)

    # send email
    smtp.sendmail(from_addr=EMAIL,
                  to_addrs=EMAIL_RECEIVERS,
                  msg=msg.as_string())
    smtp.quit()


def update_ftp_and_odsp(path_export: str, folder_name: str, dataset_id: str, ftp_server=FTP_SERVER,
                        ftp_user=FTP_USER, ftp_pass=FTP_PASS, unpublish_first=False) -> None:
    """
    Updates a dataset by uploading it to an FTP server and publishing it into data.bs.ch.

    This function performs the following steps:
    1. Checks if the content of the dataset at the specified path has changed.
    2. If changes are detected, uploads the dataset to an FTP server using provided credentials.
    3. Publishes the dataset into data.bs.ch using the provided dataset ID.
    4. Updates the hash file to reflect the current state of the dataset.

    Args:
        path_export (str): The file path to the dataset that needs to be updated.
        folder_name (str): The name of the folder on the FTP server where the dataset should be uploaded.
        dataset_id (str): The ID of the dataset to be published on data.bs.ch.
        ftp_server (str): The FTP server address.
        ftp_user (str): The FTP user name.
        ftp_pass (str): The FTP password.
        unpublish_first (bool): If True, the dataset will be unpublished before publishing it again.
    """
    if change_tracking.has_changed(path_export):
        upload_ftp(path_export, ftp_server, ftp_user, ftp_pass, folder_name)
        publish_ods_dataset_by_id(dataset_id, unpublish_first=unpublish_first)
        change_tracking.update_hash_file(path_export)


def create_indices(conn, table_name, columns_to_index=None):
    """
    Create indices for specified columns in a SQLite table.

    Parameters:
        conn (sqlite3.Connection): SQLite connection object.
        table_name (str): Name of the table to add indices to.
        columns_to_index (list): List of column names to index.
    """
    if columns_to_index is None:
        columns_to_index = []
    logging.info(f'Adding indices to SQLite table {table_name}...')
    with conn:
        for col in columns_to_index:
            # Normalize index name (for unique identification)
            index_name = col.lower().replace(' ', '_').replace('-', '_')
            # Escape the column name to handle special characters
            col_escaped = f'"{col}"'
            # Create the index if it does not already exist
            conn.execute(
                f'CREATE INDEX IF NOT EXISTS idx_{table_name}_{index_name} '
                f'ON "{table_name}" ({col_escaped})'
            )
            conn.commit()
    logging.info(f'Indices successfully created for {table_name}!')

def is_file_locked(file_path):
    """Returns True if file is locked, else False."""
    try:
        with open(file_path, "a"):
            return False
    except PermissionError:
        return True


def get_coordinates(street: str, number: str | int) -> tuple[str | None, str | None]:

    def _normalize(street, number) -> str:

        street = street.strip().lower()
        street = street.replace("ß", "ss")
    
        # normalize str. or str at the end
        if street.endswith("str.") or street.endswith("str"):
            street = re.sub(r"str\.?$", "strasse", street)

        number = str(number or "").strip().lower().replace(" ", "")
        return street, number
    def address_exact_match(req_street: str, req_number: str|int,
                        res_street: str, res_number: str|int) -> bool:

        ns_req, nn_req = _normalize(req_street, req_number)
        ns_res, nn_res = _normalize(res_street, res_number)

        return ns_req == ns_res and nn_req == nn_res
    

    def _parse_label(label: str):
        """
        extrac (str, hausnr)
        """
        left = label.split(',', 1)[0].strip()
        m = re.match(r"^(.*\S)\s+(\d+[a-zA-Z]?)$", left)
        if not m:
            return None
        street, number= m.groups()
        return street, number


    # Build the street string and parameters for the API request
    addr_str = f"{street} {number}".strip()
    params = {
        "term": addr_str,
        "maxresults": "1",        
        "partitionlimit": "1",    
        "outputformat": "centroid",  
        "apikey": API_KEY_MAPBS,    
    }

    logging.info(f'get_coordinates: Request started for "{addr_str}".')

    try:
        r = requests_get("https://api.geo.bs.ch/search/v1/search", params=params)
        data = r.json()
    except Exception as e:
        logging.exception(f'get_koordinat: Error fetching/parsing response for "{addr_str}": {e}')
        return None, None

    if not data:
        logging.warning(f'get_koordinat: No results for "{addr_str}".')
        return None, None

    label = data[0].get("label", "")
    res_street, res_number  = _parse_label(label)


    if address_exact_match(street, number, res_street, res_number):
        # Extract the geometry field (expected format: "POINT (x y)")
        point = data[0].get("geom")
        try:
            coords_str = point.replace("POINT (", "").replace(")", "").strip()
            x, y = coords_str.split()
            logging.info(f'get_coordinate: Success for "{addr_str}" → x={x}, y={y}.')
            return x, y
        except Exception as e:
            logging.exception(f'get_coordinate: Error parsing geometry "{point}" for "{addr_str}": {e}')
            return None, None
    logging.warning(f'get_coordinate: No exact match for "{addr_str}"')
    return None, None

def create_navi_link(x: str|float = None, y: str|float = None, street: str = None, number: str|int = None) -> str:

    lv95_to_wgs84 = Transformer.from_crs("EPSG:2056", "EPSG:4326", always_xy=True)
    """
    Creates a map link.
    - If street+number → coordinates from API (LV95 → WGS84)
    - If x,y → autodetect (WGS84 or Swiss coordinates)
    """
    if x is None and y is None and street is None and number is None:
        raise ValueError("At least one parameter must be provided.")
    if street is not None and number is None:
        raise ValueError("If address is provided, number must also be provided.")
    if x is not None and y is None:
        raise ValueError("If x is provided, y must also be provided.")
    if y is not None and x is None:
        raise ValueError("If y is provided, x must also be provided.")

    if street:
        e, n = get_coordinates(street, number) 
        if e is None or n is None:
            raise ValueError(f"Could not geocode '{street} {number}'")
        lon, lat = lv95_to_wgs84.transform(float(e), float(n))
    else:
        x_f, y_f = float(x), float(y)

        if -90 <= x_f <= 90 and -180 <= y_f <= 180:
            # Looks like WGS84 (lat, lon)
            lat, lon = x_f, y_f
        elif 2_480_000 <= x_f <= 2_840_000 and 1_075_000 <= y_f <= 1_296_000:
            # LV95
            lon, lat = lv95_to_wgs84.transform(x_f, y_f)
        elif 480_000 <= x_f <= 840_000 and 70_000 <= y_f <= 300_000:
            # LV03 → first shift to LV95
            e_lv95, n_lv95 = x_f + 2_000_000, y_f + 1_000_000
            lon, lat = lv95_to_wgs84.transform(e_lv95, n_lv95)
        else:
            raise ValueError(f"Coordinates ({x}, {y}) not recognized as WGS84 or Swiss system")
        
    url = f"https://opendatabs.github.io/map-links/?lat={lat}&lon={lon}"
    return url
