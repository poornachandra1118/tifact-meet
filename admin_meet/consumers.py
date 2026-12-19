import hmac
import json
from datetime import datetime
from decimal import Decimal
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from django.utils import timezone

from admin_meet.models import Attendance, BatchEnrollment, LiveClass
from student.models import StudentProfile
from trainer.models import TrainerProfile

# In-memory live room registry keyed by meeting_id
# Works directly with Channels InMemoryChannelLayer for local / single-process ASGI.
ROOMS = {}


def get_or_create_room(meeting_id: str) -> dict:
    if meeting_id not in ROOMS:
        ROOMS[meeting_id] = {
            'trainer_channel': None,
            'admitted': {},          # channel_name -> participant info dict
            'waiting': {},           # channel_name -> waiting student info dict
            'approved_user_ids': set(),  # student user_ids approved for this session
            'screen_sharer': None,   # { channel_name, username, full_name, role }
            'global_screen_share': False,
            'chat_history': [],
            'announcements': [],
        }
    elif 'approved_user_ids' not in ROOMS[meeting_id]:
        ROOMS[meeting_id]['approved_user_ids'] = set()
    return ROOMS[meeting_id]


def unique_participants(room: dict) -> list:
    """Return active participants deduplicated by user_id (latest channel wins)."""
    by_uid = {}
    for info in room.get('admitted', {}).values():
        uid = info.get('user_id') or info.get('channel_name')
        by_uid[uid] = info
    return list(by_uid.values())


def cleanup_room_if_empty(meeting_id: str) -> None:
    room = ROOMS.get(meeting_id)
    if room and not room['admitted'] and not room['waiting']:
        ROOMS.pop(meeting_id, None)


class ClassroomConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.meeting_id = self.scope['url_route']['kwargs']['meeting_id']
        self.room_group_name = f'meeting_{self.meeting_id}'
        self.is_admitted = False
        self.role = None
        self.user_id = None
        self.username = None
        self.full_name = None
        self.live_class_id = None
        self.joined_at = None
        self._left_processed = False

        query_params = parse_qs(self.scope.get('query_string', b'').decode('utf-8'))
        requested_role = (query_params.get('role') or [''])[0].lower()

        session = self.scope.get('session')
        if session is None:
            await self.close(code=4001)
            return

        auth_info = await self._authorize_connection(session, requested_role)
        if not auth_info['ok']:
            await self.accept()
            await self.send(text_data=json.dumps({
                'type': 'connection_error',
                'message': auth_info['message'],
            }))
            await self.close(code=auth_info.get('code', 4003))
            return

        self.role = auth_info['role']
        self.user_id = auth_info['user_id']
        self.username = auth_info['username']
        self.full_name = auth_info['full_name']
        self.live_class_id = auth_info['live_class_id']

        await self.accept()

        room = get_or_create_room(self.meeting_id)

        if self.role == 'trainer':
            self.is_admitted = True
            self.joined_at = timezone.now()

            # Remove any stale channel for the same trainer
            old_ch = room.get('trainer_channel')
            if old_ch and old_ch != self.channel_name:
                room['admitted'].pop(old_ch, None)

            room['trainer_channel'] = self.channel_name
            participant_info = {
                'channel_name': self.channel_name,
                'user_id': self.user_id,
                'username': self.username,
                'full_name': self.full_name,
                'role': 'trainer',
                'is_muted': False,
                'is_camera_on': True,
                'is_hand_raised': False,
                'can_share_screen': True,
            }
            room['admitted'][self.channel_name] = participant_info
            await self.channel_layer.group_add(self.room_group_name, self.channel_name)

            # Send full room state including any already-waiting students
            await self.send(text_data=json.dumps({
                'type': 'room_state',
                'your_channel': self.channel_name,
                'participants': unique_participants(room),
                'waiting_list': list(room['waiting'].values()),
                'chat_history': room['chat_history'][-100:],
                'announcements': room['announcements'][-50:],
                'global_screen_share': room['global_screen_share'],
                'screen_sharer': room['screen_sharer'],
            }))

            # Notify any admitted students that trainer (re)joined
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_peer_joined',
                    'peer': participant_info,
                    'exclude_channel': self.channel_name,
                },
            )

        else:
            # Remove any stale waiting entries for the same student
            stale_waiting = [
                ch for ch, info in room['waiting'].items()
                if info['user_id'] == self.user_id and ch != self.channel_name
            ]
            for ch in stale_waiting:
                room['waiting'].pop(ch, None)

            # Check whether this student has ALREADY been approved for this session
            # (either in memory or persisted via Attendance.join_date_time in DB).
            is_preapproved = (
                self.user_id in room['approved_user_ids']
                or bool(auth_info.get('already_approved'))
                or any(info.get('user_id') == self.user_id for info in room['admitted'].values())
            )

            if is_preapproved:
                room['approved_user_ids'].add(self.user_id)
                preserved_screen_perm = await self._evict_duplicate_student_channels(
                    room, self.user_id, keep_channel=self.channel_name
                )
                self.is_admitted = True
                self.joined_at = timezone.now()

                student_participant = {
                    'channel_name': self.channel_name,
                    'user_id': self.user_id,
                    'username': self.username,
                    'full_name': self.full_name,
                    'role': 'student',
                    'is_muted': True,
                    'is_camera_on': False,
                    'is_hand_raised': False,
                    'can_share_screen': bool(preserved_screen_perm or room['global_screen_share']),
                }
                room['admitted'][self.channel_name] = student_participant
                await self.channel_layer.group_add(self.room_group_name, self.channel_name)

                # Update Attendance record (reuses existing row, preserves initial join_date_time)
                await self._record_student_join(self.live_class_id, self.user_id)

                # If any stale waiting entries were cleared, sync trainer waiting list
                if stale_waiting and room.get('trainer_channel'):
                    await self.channel_layer.send(
                        room['trainer_channel'],
                        {
                            'type': 'trainer_waiting_update',
                            'student': None,
                            'waiting_list': list(room['waiting'].values()),
                        },
                    )

                # Admit student directly without sending an approval request to trainer
                await self.send(text_data=json.dumps({
                    'type': 'admitted',
                    'rejoined': True,
                    'your_channel': self.channel_name,
                    'participants': unique_participants(room),
                    'chat_history': room['chat_history'][-100:],
                    'announcements': room['announcements'][-50:],
                    'global_screen_share': room['global_screen_share'],
                    'screen_sharer': room['screen_sharer'],
                }))

                # Sync active participant list across room immediately
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'participants_updated',
                            'participants': unique_participants(room),
                        },
                    },
                )
            else:
                # First time joining this session -> enter Waiting Room until trainer approves
                waiting_info = {
                    'channel_name': self.channel_name,
                    'user_id': self.user_id,
                    'username': self.username,
                    'full_name': self.full_name,
                    'role': 'student',
                    'requested_at': timezone.localtime().strftime('%H:%M:%S'),
                }
                room['waiting'][self.channel_name] = waiting_info

                await self.send(text_data=json.dumps({
                    'type': 'waiting_for_approval',
                    'your_channel': self.channel_name,
                    'session_title': auth_info['session_title'],
                    'batch_title': auth_info['batch_title'],
                    'trainer_name': auth_info['trainer_name'],
                    'trainer_present': room['trainer_channel'] is not None,
                }))

                # Notify trainer immediately so they can allow the student in
                trainer_ch = room.get('trainer_channel')
                if trainer_ch:
                    await self.channel_layer.send(
                        trainer_ch,
                        {
                            'type': 'trainer_waiting_update',
                            'student': waiting_info,
                            'waiting_list': list(room['waiting'].values()),
                        },
                    )

    async def disconnect(self, close_code):
        room = ROOMS.get(self.meeting_id)
        if not room:
            return

        if self.role == 'trainer':
            if room.get('trainer_channel') == self.channel_name:
                room['trainer_channel'] = None
            room['admitted'].pop(self.channel_name, None)

            if room.get('screen_sharer') and room['screen_sharer']['channel_name'] == self.channel_name:
                room['screen_sharer'] = None
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'screen_share_state',
                            'active': False,
                            'channel_name': self.channel_name,
                            'username': self.username,
                            'full_name': self.full_name,
                            'role': 'trainer',
                        },
                    },
                )

            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'peer_left',
                        'channel_name': self.channel_name,
                        'user_id': self.user_id,
                        'username': self.username,
                        'full_name': self.full_name,
                        'role': 'trainer',
                        'participants': unique_participants(room),
                    },
                },
            )
        elif self.role == 'student':
            await self._remove_student_from_room(room)

        cleanup_room_if_empty(self.meeting_id)

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            return

        action = data.get('action')
        room = ROOMS.get(self.meeting_id)
        if not room:
            return

        # ── Trainer-only Waiting Room Admission Controls ──
        if action == 'admit_student' and self.role == 'trainer':
            target_ch = data.get('target_channel')
            await self._admit_single_student(room, target_ch)
            return

        if action == 'admit_all' and self.role == 'trainer':
            for target_ch in list(room['waiting'].keys()):
                await self._admit_single_student(room, target_ch)
            return

        if action == 'deny_student' and self.role == 'trainer':
            target_ch = data.get('target_channel')
            waiting_info = room['waiting'].pop(target_ch, None)
            if waiting_info:
                await self.channel_layer.send(
                    target_ch,
                    {
                        'type': 'student_denied_event',
                        'message': 'The trainer declined your request to join this session.',
                    },
                )
                await self.send(text_data=json.dumps({
                    'type': 'waiting_list_updated',
                    'waiting_list': list(room['waiting'].values()),
                }))
            return

        if action == 'end_class' and self.role == 'trainer':
            await self._end_live_class(room)
            return

        # ── Explicit student cancel/leave (works BEFORE and AFTER approval!) ──
        if action in ('cancel_join', 'leave_room') and self.role == 'student':
            await self._remove_student_from_room(room)
            cleanup_room_if_empty(self.meeting_id)
            return

        # All other actions require being admitted into the meeting room
        if not self.is_admitted:
            return

        # ── Newly admitted student signals media is ready for WebRTC offers ──
        if action == 'peer_ready':
            peer_info = room['admitted'].get(self.channel_name)
            if peer_info:
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_peer_joined',
                        'peer': peer_info,
                        'exclude_channel': self.channel_name,
                    },
                )
            return

        # ── WebRTC Signaling Relay (SDP Offer / Answer / ICE Candidate) ──
        if action == 'signal':
            target_ch = data.get('target_channel')
            signal_data = data.get('data')
            if target_ch and signal_data and target_ch in room['admitted']:
                await self.channel_layer.send(
                    target_ch,
                    {
                        'type': 'relay_signal',
                        'sender_channel': self.channel_name,
                        'sender_name': self.full_name or self.username,
                        'sender_username': self.username,
                        'sender_role': self.role,
                        'data': signal_data,
                    },
                )
            return

        # ── Mic / Camera state sync ──
        if action == 'media_state':
            peer = room['admitted'].get(self.channel_name)
            if peer:
                if 'is_muted' in data:
                    peer['is_muted'] = bool(data['is_muted'])
                if 'is_camera_on' in data:
                    peer['is_camera_on'] = bool(data['is_camera_on'])
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'media_state_updated',
                            'channel_name': self.channel_name,
                            'is_muted': peer['is_muted'],
                            'is_camera_on': peer['is_camera_on'],
                            'participants': unique_participants(room),
                        },
                    },
                )
            return

        # ── Screen Share state broadcast ──
        if action == 'screen_share_state':
            active = bool(data.get('active'))
            peer = room['admitted'].get(self.channel_name)
            if not peer:
                return
            if self.role != 'trainer' and active and not (peer.get('can_share_screen') or room['global_screen_share']):
                return

            if active:
                room['screen_sharer'] = {
                    'channel_name': self.channel_name,
                    'username': self.username,
                    'full_name': self.full_name,
                    'role': self.role,
                }
            else:
                if room.get('screen_sharer') and room['screen_sharer']['channel_name'] == self.channel_name:
                    room['screen_sharer'] = None

            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'screen_share_state',
                        'active': active,
                        'channel_name': self.channel_name,
                        'username': self.username,
                        'full_name': self.full_name,
                        'role': self.role,
                    },
                },
            )
            return

        # ── Hand Raise (Student) ──
        if action == 'hand_raise':
            raised = bool(data.get('raised'))
            peer = room['admitted'].get(self.channel_name)
            if peer:
                peer['is_hand_raised'] = raised
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'hand_raise_updated',
                            'channel_name': self.channel_name,
                            'username': self.username,
                            'full_name': self.full_name,
                            'raised': raised,
                            'participants': unique_participants(room),
                        },
                    },
                )
            return

        # ── Trainer Screen Share Permission Controls ──
        if action == 'global_screen_share' and self.role == 'trainer':
            allowed = bool(data.get('allowed'))
            room['global_screen_share'] = allowed
            for ch, p in room['admitted'].items():
                if p['role'] == 'student':
                    p['can_share_screen'] = allowed
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'global_screen_share_updated',
                        'allowed': allowed,
                        'participants': unique_participants(room),
                    },
                },
            )
            return

        if action == 'grant_screen_share' and self.role == 'trainer':
            target_ch = data.get('target_channel')
            allowed = bool(data.get('allowed', True))
            peer = room['admitted'].get(target_ch)
            if peer:
                peer['can_share_screen'] = allowed
                peer['is_hand_raised'] = False
                await self.channel_layer.send(
                    target_ch,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'screen_share_permission',
                            'allowed': allowed,
                        },
                    },
                )
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'participants_updated',
                            'participants': unique_participants(room),
                        },
                    },
                )
            return

        # ── Live Chat ──
        if action == 'chat':
            message = (data.get('message') or '').strip()
            if not message:
                return
            entry = {
                'sender_channel': self.channel_name,
                'username': self.username,
                'full_name': self.full_name,
                'role': 'Trainer' if self.role == 'trainer' else 'Student',
                'message': message[:1000],
                'timestamp': timezone.localtime().strftime('%H:%M'),
            }
            room['chat_history'].append(entry)
            if len(room['chat_history']) > 200:
                room['chat_history'] = room['chat_history'][-200:]

            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'chat_message',
                        **entry,
                    },
                },
            )
            return

        # ── Trainer Announcements ──
        if action == 'announcement' and self.role == 'trainer':
            content = (data.get('content') or '').strip()
            if not content:
                return
            entry = {
                'content': content[:1000],
                'sender': self.full_name or self.username,
                'timestamp': timezone.localtime().strftime('%H:%M'),
            }
            room['announcements'].append(entry)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'announcement',
                        **entry,
                    },
                },
            )
            return

    # ==========================================
    #  INTERNAL HELPER METHODS
    # ==========================================

    async def _evict_duplicate_student_channels(self, room: dict, student_user_id: str, keep_channel: str) -> bool:
        """
        Ensure a student never appears twice in room['admitted'].
        Removes any stale channel for the same student_user_id, notifies peers,
        and returns whether the previous session had screen-share permission.
        """
        preserved_screen_perm = False
        stale_channels = [
            ch for ch, info in list(room['admitted'].items())
            if info.get('user_id') == student_user_id and ch != keep_channel
        ]
        for old_ch in stale_channels:
            old_info = room['admitted'].pop(old_ch, None)
            if not old_info:
                continue
            if old_info.get('can_share_screen'):
                preserved_screen_perm = True
            if room.get('screen_sharer') and room['screen_sharer'].get('channel_name') == old_ch:
                room['screen_sharer'] = None
            await self.channel_layer.group_discard(self.room_group_name, old_ch)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'peer_left',
                        'channel_name': old_ch,
                        'user_id': student_user_id,
                        'username': old_info.get('username'),
                        'full_name': old_info.get('full_name'),
                        'role': 'student',
                        'replaced': True,
                        'participants': unique_participants(room),
                    },
                },
            )
        return preserved_screen_perm

    async def _remove_student_from_room(self, room: dict) -> None:
        """
        Idempotently remove a leaving/cancelling student from waiting or admitted lists.
        Preserves session approval status in room['approved_user_ids'] and DB Attendance
        so an already-approved student can rejoin directly without re-approval.
        """
        if self._left_processed:
            return
        self._left_processed = True

        # 1. Cancel any pending waiting request(s) for this student immediately
        removed_waiting = room['waiting'].pop(self.channel_name, None)
        extra_waiting = [
            ch for ch, info in list(room['waiting'].items())
            if info.get('user_id') == self.user_id
        ]
        for ch in extra_waiting:
            room['waiting'].pop(ch, None)

        if (removed_waiting or extra_waiting) and room.get('trainer_channel'):
            await self.channel_layer.send(
                room['trainer_channel'],
                {
                    'type': 'trainer_waiting_update',
                    'student': None,
                    'cancelled_user_id': self.user_id,
                    'cancelled_channel': self.channel_name,
                    'waiting_list': list(room['waiting'].values()),
                },
            )

        # 2. Remove from active admitted meeting (keeping approval status unchanged!)
        was_admitted = room['admitted'].pop(self.channel_name, None)
        if was_admitted:
            self.is_admitted = False
            if room.get('screen_sharer') and room['screen_sharer']['channel_name'] == self.channel_name:
                room['screen_sharer'] = None
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'broadcast_event',
                        'payload': {
                            'type': 'screen_share_state',
                            'active': False,
                            'channel_name': self.channel_name,
                            'username': self.username,
                            'full_name': self.full_name,
                            'role': 'student',
                        },
                    },
                )

            await self.channel_layer.group_discard(self.room_group_name, self.channel_name)
            await self._record_student_leave(self.live_class_id, self.user_id, self.joined_at)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'broadcast_event',
                    'payload': {
                        'type': 'peer_left',
                        'channel_name': self.channel_name,
                        'user_id': self.user_id,
                        'username': self.username,
                        'full_name': self.full_name,
                        'role': 'student',
                        'participants': unique_participants(room),
                    },
                },
            )

    async def _admit_single_student(self, room: dict, target_ch: str):
        waiting_info = room['waiting'].pop(target_ch, None)
        if not waiting_info:
            # Sync trainer UI in case student already cancelled/left before click arrived
            await self.send(text_data=json.dumps({
                'type': 'waiting_list_updated',
                'waiting_list': list(room['waiting'].values()),
                'participants': unique_participants(room),
            }))
            return

        student_uid = waiting_info['user_id']
        # Save session-level approval so future rejoins skip waiting room
        room['approved_user_ids'].add(student_uid)

        # Remove any stale duplicate channel for the same student
        preserved_screen_perm = await self._evict_duplicate_student_channels(
            room, student_uid, keep_channel=target_ch
        )

        student_participant = {
            'channel_name': target_ch,
            'user_id': student_uid,
            'username': waiting_info['username'],
            'full_name': waiting_info['full_name'],
            'role': 'student',
            'is_muted': True,  # Students join muted to listen cleanly, can unmute anytime
            'is_camera_on': False,
            'is_hand_raised': False,
            'can_share_screen': bool(preserved_screen_perm or room['global_screen_share']),
        }
        room['admitted'][target_ch] = student_participant

        # Record Attendance join in DB (also persists session-level approval across reconnects)
        await self._record_student_join(self.live_class_id, student_uid)

        # Tell the student consumer to mark itself admitted and join the group
        await self.channel_layer.send(
            target_ch,
            {
                'type': 'student_admitted_event',
                'payload': {
                    'type': 'admitted',
                    'rejoined': False,
                    'your_channel': target_ch,
                    'participants': unique_participants(room),
                    'chat_history': room['chat_history'][-100:],
                    'announcements': room['announcements'][-50:],
                    'global_screen_share': room['global_screen_share'],
                    'screen_sharer': room['screen_sharer'],
                },
            },
        )

        # Update trainer's waiting list and participants list
        await self.send(text_data=json.dumps({
            'type': 'waiting_list_updated',
            'waiting_list': list(room['waiting'].values()),
            'participants': unique_participants(room),
        }))

    async def _end_live_class(self, room: dict):
        await self._finalize_class_attendance(self.live_class_id)

        # Notify all admitted participants
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'class_ended_event',
                'message': 'The trainer has ended this live session.',
            },
        )

        # Notify any still-waiting students
        for wait_ch in list(room['waiting'].keys()):
            await self.channel_layer.send(
                wait_ch,
                {
                    'type': 'class_ended_event',
                    'message': 'The trainer has ended this live session.',
                },
            )

        ROOMS.pop(self.meeting_id, None)

    # ==========================================
    #  CHANNEL LAYER EVENT HANDLERS
    # ==========================================

    async def student_admitted_event(self, event):
        self.is_admitted = True
        self.joined_at = timezone.now()
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)
        await self.send(text_data=json.dumps(event['payload']))

    async def student_denied_event(self, event):
        await self.send(text_data=json.dumps({
            'type': 'access_denied',
            'message': event.get('message', 'Access denied.'),
        }))
        await self.close(code=4003)

    async def trainer_waiting_update(self, event):
        await self.send(text_data=json.dumps({
            'type': 'student_waiting',
            'student': event.get('student'),
            'cancelled_user_id': event.get('cancelled_user_id'),
            'cancelled_channel': event.get('cancelled_channel'),
            'waiting_list': event.get('waiting_list', []),
        }))

    async def broadcast_peer_joined(self, event):
        if event.get('exclude_channel') == self.channel_name:
            return
        room = ROOMS.get(self.meeting_id, {})
        await self.send(text_data=json.dumps({
            'type': 'peer_joined',
            'peer': event['peer'],
            'should_initiate_offer': True,
            'participants': unique_participants(room),
        }))

    async def relay_signal(self, event):
        await self.send(text_data=json.dumps({
            'type': 'signal',
            'sender_channel': event['sender_channel'],
            'sender_name': event['sender_name'],
            'sender_username': event['sender_username'],
            'sender_role': event['sender_role'],
            'data': event['data'],
        }))

    async def broadcast_event(self, event):
        await self.send(text_data=json.dumps(event['payload']))

    async def class_ended_event(self, event):
        await self.send(text_data=json.dumps({
            'type': 'class_ended',
            'message': event.get('message', 'Class ended.'),
        }))
        await self.close(code=1000)

    # ==========================================
    #  DATABASE HELPERS
    # ==========================================

    @database_sync_to_async
    def _authorize_connection(self, session, requested_role: str) -> dict:
        try:
            live_class = LiveClass.objects.select_related('batch', 'batch__trainer').get(
                meeting_id=self.meeting_id
            )
        except LiveClass.DoesNotExist:
            return {'ok': False, 'message': 'Live session not found.', 'code': 4004}

        trainer_id = session.get('trainer_id')
        student_id = session.get('student_id')

        # Resolve role cleanly (explicit ?role= overrides ambiguity when testing both in one browser)
        role = requested_role
        if role not in ('trainer', 'student'):
            if trainer_id:
                role = 'trainer'
            elif student_id:
                role = 'student'

        if role == 'trainer':
            if not trainer_id:
                return {'ok': False, 'message': 'Trainer login required.', 'code': 4001}
            from admin_meet.subscription_utils import enforce_expired_subscriptions
            enforce_expired_subscriptions()
            try:
                trainer = TrainerProfile.objects.select_related('created_by_admin').get(
                    trainer_id=trainer_id,
                    trainer_status='active',
                    is_active=True,
                )
            except (TrainerProfile.DoesNotExist, ValueError):
                return {'ok': False, 'message': 'Your trainer account is inactive or invalid.', 'code': 4001}
            if trainer.created_by_admin and (not trainer.created_by_admin.is_active or trainer.created_by_admin.is_subscription_expired):
                return {'ok': False, 'message': 'Institute subscription is inactive or expired.', 'code': 4003}

            db_tr_token = (trainer.active_session_token or '').strip()
            sess_tr_token = (session.get('trainer_session_token') or '').strip()
            if db_tr_token and (not sess_tr_token or not hmac.compare_digest(sess_tr_token, db_tr_token)):
                return {
                    'ok': False,
                    'message': 'You have been logged out because this trainer account was signed in on another device or browser.',
                    'code': 4001,
                }

            if str(live_class.batch.trainer.trainer_id) != str(trainer.trainer_id):
                return {'ok': False, 'message': 'You are not the assigned trainer for this batch.', 'code': 4003}

            if live_class.status == 'cancelled':
                return {'ok': False, 'message': 'This session was cancelled.', 'code': 4003}

            if live_class.status != 'active':
                live_class.status = 'active'
                if not live_class.actual_start_time:
                    live_class.actual_start_time = timezone.now()
                live_class.save(update_fields=['status', 'actual_start_time'])

            return {
                'ok': True,
                'role': 'trainer',
                'user_id': str(trainer.trainer_id),
                'username': trainer.trainer_username,
                'full_name': trainer.trainer_full_name,
                'live_class_id': str(live_class.class_id),
                'session_title': live_class.session_title,
                'batch_title': live_class.batch.batch_title,
                'trainer_name': trainer.trainer_full_name,
            }

        if role == 'student':
            if not student_id:
                return {'ok': False, 'message': 'Student login required.', 'code': 4001}
            from admin_meet.subscription_utils import enforce_expired_subscriptions
            enforce_expired_subscriptions()
            try:
                student = StudentProfile.objects.select_related('created_by_admin').get(
                    student_id=student_id,
                    is_active=True,
                )
            except (StudentProfile.DoesNotExist, ValueError):
                return {'ok': False, 'message': 'Your student account is inactive or invalid.', 'code': 4001}
            if student.created_by_admin and (not student.created_by_admin.is_active or student.created_by_admin.is_subscription_expired):
                return {'ok': False, 'message': 'Institute subscription is inactive or expired.', 'code': 4003}

            db_st_token = (student.active_session_token or '').strip()
            sess_st_token = (session.get('student_session_token') or '').strip()
            if db_st_token and (not sess_st_token or not hmac.compare_digest(sess_st_token, db_st_token)):
                return {
                    'ok': False,
                    'message': 'You have been logged out because this student account was signed in on another device or browser.',
                    'code': 4001,
                }

            enrolled = BatchEnrollment.objects.filter(
                batch=live_class.batch,
                student=student,
                status='active',
            ).exists()
            if not enrolled:
                return {'ok': False, 'message': 'You are not enrolled in this batch.', 'code': 4003}

            if live_class.status != 'active':
                return {
                    'ok': False,
                    'message': 'This live class is not currently active.',
                    'code': 4003,
                }

            already_approved = Attendance.objects.filter(
                live_class=live_class,
                student=student,
                join_date_time__isnull=False,
            ).exists()

            return {
                'ok': True,
                'role': 'student',
                'user_id': str(student.student_id),
                'username': student.student_username,
                'full_name': student.student_fullname,
                'live_class_id': str(live_class.class_id),
                'session_title': live_class.session_title,
                'batch_title': live_class.batch.batch_title,
                'trainer_name': live_class.batch.trainer.trainer_full_name,
                'already_approved': already_approved,
            }

        return {'ok': False, 'message': 'Authentication required.', 'code': 4001}

    @database_sync_to_async
    def _record_student_join(self, live_class_id: str, student_id: str) -> None:
        try:
            live_class = LiveClass.objects.get(class_id=live_class_id)
            student = StudentProfile.objects.get(student_id=student_id)
        except (LiveClass.DoesNotExist, StudentProfile.DoesNotExist):
            return

        now = timezone.now()
        att, created = Attendance.objects.get_or_create(
            live_class=live_class,
            student=student,
            defaults={
                'join_date_time': now,
                'attendance_status': 'present',
            },
        )
        if not att.join_date_time:
            att.join_date_time = now
            if live_class.actual_start_time:
                delay_min = (att.join_date_time - live_class.actual_start_time).total_seconds() / 60.0
                att.attendance_status = 'late' if delay_min > 15 else 'present'
            else:
                att.attendance_status = 'present'
        elif created:
            if live_class.actual_start_time:
                delay_min = (att.join_date_time - live_class.actual_start_time).total_seconds() / 60.0
                att.attendance_status = 'late' if delay_min > 15 else 'present'
            else:
                att.attendance_status = 'present'
        # Clear leave_date_time when student rejoins so active attendance continues cleanly
        att.leave_date_time = None
        att.save(update_fields=['join_date_time', 'leave_date_time', 'attendance_status'])

    @database_sync_to_async
    def _record_student_leave(self, live_class_id: str, student_id: str, joined_at: datetime | None) -> None:
        try:
            att = Attendance.objects.select_related('live_class').get(
                live_class_id=live_class_id,
                student_id=student_id,
            )
        except Attendance.DoesNotExist:
            return

        now = timezone.now()
        att.leave_date_time = now
        start_ref = joined_at or att.join_date_time or now
        elapsed_min = max(1, int(round((now - start_ref).total_seconds() / 60.0)))
        att.total_attended_minutes = (att.total_attended_minutes or 0) + elapsed_min

        # Estimate attendance percentage against session elapsed duration
        lc = att.live_class
        if lc.actual_start_time:
            session_min = max(1, int(round((now - lc.actual_start_time).total_seconds() / 60.0)))
            pct = min(100.0, round((att.total_attended_minutes / session_min) * 100.0, 2))
            att.attendance_percentage = Decimal(str(pct))

        att.save(update_fields=['leave_date_time', 'total_attended_minutes', 'attendance_percentage'])

    @database_sync_to_async
    def _finalize_class_attendance(self, live_class_id: str) -> None:
        try:
            live_class = LiveClass.objects.select_related('batch').get(class_id=live_class_id)
        except LiveClass.DoesNotExist:
            return

        now = timezone.now()
        live_class.status = 'completed'
        if not live_class.actual_start_time:
            live_class.actual_start_time = now
        live_class.actual_end_time = now
        live_class.save(update_fields=['status', 'actual_start_time', 'actual_end_time'])

        session_minutes = max(1, int(round((now - live_class.actual_start_time).total_seconds() / 60.0)))

        enrollments = BatchEnrollment.objects.filter(
            batch=live_class.batch, status='active'
        ).select_related('student')

        for enr in enrollments:
            att, created = Attendance.objects.get_or_create(
                live_class=live_class,
                student=enr.student,
                defaults={'attendance_status': 'absent', 'total_attended_minutes': 0, 'attendance_percentage': Decimal('0.00')},
            )
            if att.join_date_time:
                if not att.leave_date_time:
                    att.leave_date_time = now
                    elapsed = max(1, int(round((now - att.join_date_time).total_seconds() / 60.0)))
                    att.total_attended_minutes = max(att.total_attended_minutes or 0, elapsed)
                pct = min(100.0, round((att.total_attended_minutes / session_minutes) * 100.0, 2))
                att.attendance_percentage = Decimal(str(pct))
                if att.attendance_status != 'late':
                    att.attendance_status = 'present' if pct >= 50 else 'partial'
                att.save(update_fields=['leave_date_time', 'total_attended_minutes', 'attendance_percentage', 'attendance_status'])
