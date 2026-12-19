// Academy LMS - Real-Time Meeting Room Controller (Django Channels + WebRTC)
document.addEventListener('DOMContentLoaded', () => {
    const config = window.classroomConfig;
    if (!config) return;

    /* ── DOM refs ──────────────────────────── */
    const localVideo          = document.getElementById('local-video');
    const localVideoContainer = document.getElementById('local-video-container');
    const videoGrid           = document.getElementById('video-grid');
    const screenShareStage    = document.getElementById('screen-share-stage');
    const screenShareVideo    = document.getElementById('screen-share-video');
    const screenShareLabel    = document.getElementById('screen-share-label');

    const toggleMicBtn        = document.getElementById('toggle-mic');
    const toggleVideoBtn      = document.getElementById('toggle-video');
    const shareScreenBtn      = document.getElementById('share-screen');
    const screenLockIcon      = document.getElementById('screen-lock-icon');
    const raiseHandBtn        = document.getElementById('raise-hand');
    const leaveClassBtn       = document.getElementById('leave-class');
    const endClassBtn         = document.getElementById('end-class-btn');
    const recordBtn           = document.getElementById('record-class');
    const recordingBadge      = document.getElementById('recording-badge');
    const wsStatusBadge       = document.getElementById('ws-status-badge');
    const audioUnlockBtn      = document.getElementById('audio-unlock-btn');

    const participantList     = document.getElementById('participant-list');
    const participantCount    = document.getElementById('participant-count');
    const chatInput           = document.getElementById('chat-input');
    const sendChatBtn         = document.getElementById('send-chat-btn');
    const chatMessageList     = document.getElementById('chat-message-list');
    const announcementInput   = document.getElementById('announcement-input');
    const sendAnnouncementBtn = document.getElementById('send-announcement-btn');
    const announcementList    = document.getElementById('announcement-list');
    const globalScreenToggle  = document.getElementById('globalScreenToggle');
    const modalPermsList      = document.getElementById('modal-student-permissions-list');
    const timerEl             = document.getElementById('timer');

    // Waiting Room UI refs
    const waitingOverlay      = document.getElementById('waiting-overlay');
    const waitingStatusTitle  = document.getElementById('waiting-status-title');
    const waitingStatusText   = document.getElementById('waiting-status-text');
    const waitingCancelBtn    = document.getElementById('waiting-cancel-btn');
    const waitingAlertBar     = document.getElementById('waiting-alert-bar');
    const waitingInlineList   = document.getElementById('waiting-inline-list');
    const waitingCountBadge   = document.getElementById('waiting-count-badge');
    const waitingTabBadge     = document.getElementById('waiting-tab-badge');
    const waitingLobbySection = document.getElementById('waiting-lobby-section');
    const waitingLobbyList    = document.getElementById('waiting-lobby-list');
    const admitAllBtn         = document.getElementById('admit-all-btn');

    /* ── State ─────────────────────────────── */
    let socket = null;
    let meshManager = null;
    let localStream = null;
    let screenStream = null;
    let myChannel = null;
    let isAdmitted = !!config.isTrainer;

    // Trainer starts unmuted + camera on; student starts muted + camera off (can unmute anytime!)
    let isMicOn = !!config.isTrainer;
    let isCameraOn = !!config.isTrainer;
    let isScreenSharing = false;
    let isHandRaised = false;
    let isRecording = false;
    let mediaRecorder = null;
    let recordedChunks = [];
    let isScreenShareAllowed = !!config.isTrainer;

    let participants = [];
    let waitingStudents = [];
    let currentScreenSharer = null; // { channel_name, username, full_name, role }
    let latestHandRaiseChannel = null;
    let intentionallyLeft = false;
    let exitSent = false;

    function dedupeParticipants(list) {
        const byUid = new Map();
        (list || []).forEach((p) => {
            if (!p) return;
            const key = p.user_id || p.channel_name;
            if (key) byUid.set(key, p);
        });
        return Array.from(byUid.values());
    }

    function exitRoomGracefully(explicitAction) {
        if (exitSent) return;
        exitSent = true;
        intentionallyLeft = true;
        if (!config.isTrainer) {
            const actionName = explicitAction || (isAdmitted ? 'leave_room' : 'cancel_join');
            sendWS({ action: actionName });
        }
        if (isRecording) stopRecording();
        if (meshManager) meshManager.closeAll();
        if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) {
            try { socket.close(1000, 'user_left'); } catch (_) {}
        }
    }

    /* ══════════════════════════════════════
       1. WEBSOCKET CONNECTION
       ══════════════════════════════════════ */
    function connectWebSocket() {
        const wsProtocol = window.location.protocol === 'https:' ? 'wss://' : 'ws://';
        const roleParam = config.isTrainer ? 'trainer' : 'student';
        const wsUrl = wsProtocol + window.location.host + '/ws/meeting/' + encodeURIComponent(config.meetingKey) + '/?role=' + roleParam;

        socket = new WebSocket(wsUrl);

        socket.onopen = () => {
            setWsBadge('Live', 'bg-success');
        };

        socket.onmessage = async (event) => {
            let msg;
            try { msg = JSON.parse(event.data); } catch (_) { return; }
            await handleServerMessage(msg);
        };

        socket.onclose = () => {
            if (!intentionallyLeft) {
                setWsBadge('Disconnected', 'bg-danger');
            }
        };

        socket.onerror = () => {
            setWsBadge('Connection Error', 'bg-danger');
        };
    }

    function sendWS(payload) {
        if (socket && socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify(payload));
        }
    }

    function setWsBadge(text, cls) {
        if (!wsStatusBadge) return;
        wsStatusBadge.className = 'badge ' + cls;
        wsStatusBadge.textContent = text;
    }

    /* ══════════════════════════════════════
       2. HANDLE SERVER WEBSOCKET EVENTS
       ══════════════════════════════════════ */
    async function handleServerMessage(msg) {
        switch (msg.type) {
            case 'connection_error': {
                intentionallyLeft = true;
                if (waitingStatusTitle) waitingStatusTitle.textContent = 'Cannot Join Session';
                if (waitingStatusText) waitingStatusText.textContent = msg.message || 'Unable to connect.';
                alert(msg.message || 'Unable to connect to this live session.');
                window.location.href = config.dashboardUrl;
                break;
            }

            // Trainer initial room state
            case 'room_state': {
                myChannel = msg.your_channel;
                participants = dedupeParticipants(msg.participants);
                waitingStudents = msg.waiting_list || [];
                currentScreenSharer = msg.screen_sharer || null;

                if (globalScreenToggle) globalScreenToggle.checked = !!msg.global_screen_share;

                await initLocalMedia();
                renderParticipantsList();
                syncParticipantTiles();
                renderWaitingList();
                renderChatHistory(msg.chat_history || []);
                renderAnnouncementsHistory(msg.announcements || []);
                appendSystemChat('Live classroom started. Waiting for enrolled students to join.');

                // Connect to any already-admitted students if trainer reconnected
                for (const p of participants) {
                    if (p.channel_name !== myChannel) {
                        await meshManager.addPeer(p.channel_name, p, true);
                    }
                }
                break;
            }

            // Student waiting room state
            case 'waiting_for_approval': {
                myChannel = msg.your_channel;
                if (waitingOverlay) waitingOverlay.classList.remove('d-none');
                if (waitingStatusTitle) waitingStatusTitle.textContent = 'Waiting for Trainer Approval';
                if (waitingStatusText) {
                    waitingStatusText.innerHTML = msg.trainer_present
                        ? 'Your request has been sent to <strong>' + escapeHtml(msg.trainer_name) + '</strong>. Please wait to be allowed into the class.'
                        : 'Waiting for <strong>' + escapeHtml(msg.trainer_name) + '</strong> to enter the room and admit you...';
                }
                break;
            }

            // Trainer receives notification that a student is waiting or cancelled
            case 'student_waiting': {
                waitingStudents = msg.waiting_list || [];
                renderWaitingList();
                if (msg.student && window.LMS && LMS.toast) {
                    const toastContainer = document.getElementById('toast-container');
                    LMS.toast(escapeHtml(msg.student.full_name || msg.student.username) + ' is waiting to join the class.', 'warning');
                    if (toastContainer && toastContainer.lastElementChild && msg.student.user_id) {
                        toastContainer.lastElementChild.dataset.waitingUid = msg.student.user_id;
                    }
                } else if (msg.cancelled_user_id) {
                    document.querySelectorAll('#toast-container .toast[data-waiting-uid="' + msg.cancelled_user_id + '"]').forEach((t) => t.remove());
                }
                break;
            }

            case 'waiting_list_updated': {
                waitingStudents = msg.waiting_list || [];
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                renderWaitingList();
                renderParticipantsList();
                syncParticipantTiles();
                break;
            }

            // Student has been admitted by trainer (or rejoined directly if pre-approved)!
            case 'admitted': {
                isAdmitted = true;
                myChannel = msg.your_channel;
                participants = dedupeParticipants(msg.participants);
                currentScreenSharer = msg.screen_sharer || null;
                isScreenShareAllowed = !!msg.global_screen_share;
                updateStudentScreenShareButton();

                if (waitingOverlay) waitingOverlay.classList.add('d-none');

                await initLocalMedia();
                renderParticipantsList();
                syncParticipantTiles();
                renderChatHistory(msg.chat_history || []);
                renderAnnouncementsHistory(msg.announcements || []);
                appendSystemChat(
                    msg.rejoined
                        ? 'Welcome back! Rejoined the live class directly (already approved for this session).'
                        : 'You have been admitted to the live class! Your mic starts muted — click Mic to unmute and speak.'
                );

                // Notify server that student's media/WebRTC receiver is ready so existing peers send offers
                sendWS({ action: 'peer_ready' });

                // Connect deterministically to any already-admitted classmates (handles "Allow All" bursts cleanly)
                for (const p of participants) {
                    if (p.channel_name && p.channel_name !== myChannel && p.role !== 'trainer' && myChannel < p.channel_name) {
                        await meshManager.addPeer(p.channel_name, p, true);
                    }
                }
                break;
            }

            // Student was declined by trainer
            case 'access_denied': {
                intentionallyLeft = true;
                if (waitingStatusTitle) waitingStatusTitle.textContent = 'Entry Declined';
                if (waitingStatusText) waitingStatusText.textContent = msg.message || 'The trainer declined your request.';
                setTimeout(() => { window.location.href = config.dashboardUrl; }, 2200);
                break;
            }

            // A peer is ready to negotiate WebRTC
            case 'peer_joined': {
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                renderParticipantsList();
                syncParticipantTiles();

                const peer = msg.peer;
                if (peer && peer.channel_name !== myChannel && !(peer.user_id && config.userId && peer.user_id === config.userId) && meshManager) {
                    const label = peer.full_name || peer.username;
                    appendSystemChat(escapeHtml(label) + ' (' + (peer.role === 'trainer' ? 'Trainer' : 'Student') + ') joined the class.');
                    // Deterministic initiator tie-breaking prevents glare when Trainer clicks "Allow All"
                    const shouldInitiate = config.isTrainer
                        ? true
                        : (peer.role === 'trainer' ? false : (myChannel < peer.channel_name));
                    await meshManager.addPeer(peer.channel_name, peer, shouldInitiate);
                }
                break;
            }

            case 'peer_left': {
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                if (meshManager && msg.channel_name) {
                    meshManager.removePeer(msg.channel_name);
                }
                if (currentScreenSharer && currentScreenSharer.channel_name === msg.channel_name) {
                    currentScreenSharer = null;
                    updateScreenShareStage();
                }
                renderParticipantsList();
                syncParticipantTiles();
                if (!msg.replaced) {
                    const leftName = msg.full_name || msg.username || 'Participant';
                    appendSystemChat(escapeHtml(leftName) + ' left the class.');
                }
                break;
            }

            case 'signal': {
                if (meshManager && msg.sender_channel && msg.data) {
                    await meshManager.handleSignalingData(
                        msg.sender_channel,
                        {
                            channel_name: msg.sender_channel,
                            username: msg.sender_username,
                            full_name: msg.sender_name,
                            role: msg.sender_role
                        },
                        msg.data
                    );
                }
                break;
            }

            case 'media_state_updated': {
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                renderParticipantsList();
                syncParticipantTiles();
                updateRemoteMuteBadge(msg.channel_name, msg.is_muted);
                break;
            }

            case 'screen_share_state': {
                if (msg.active) {
                    currentScreenSharer = {
                        channel_name: msg.channel_name,
                        username: msg.username,
                        full_name: msg.full_name,
                        role: msg.role
                    };
                    appendSystemChat('🖥️ ' + escapeHtml(msg.full_name || msg.username) + ' started sharing their screen.');
                } else {
                    if (currentScreenSharer && currentScreenSharer.channel_name === msg.channel_name) {
                        currentScreenSharer = null;
                    }
                    appendSystemChat('🖥️ ' + escapeHtml(msg.full_name || msg.username) + ' stopped sharing their screen.');
                }
                updateScreenShareStage();
                syncParticipantTiles();
                break;
            }

            case 'hand_raise_updated': {
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                renderParticipantsList();
                renderHandRaisePermissionsModal();

                if (msg.raised) {
                    appendSystemChat('✋ ' + escapeHtml(msg.full_name || msg.username) + ' raised their hand.');
                    if (config.isTrainer) {
                        showHandRaiseToast(msg.channel_name, msg.full_name || msg.username);
                    }
                }
                break;
            }

            case 'global_screen_share_updated': {
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                if (!config.isTrainer) {
                    isScreenShareAllowed = !!msg.allowed;
                    updateStudentScreenShareButton();
                }
                renderParticipantsList();
                appendSystemChat(msg.allowed ? '🟢 Trainer enabled student screen sharing.' : '🔴 Trainer disabled student screen sharing.');
                break;
            }

            case 'screen_share_permission': {
                if (!config.isTrainer) {
                    isScreenShareAllowed = !!msg.allowed;
                    updateStudentScreenShareButton();
                    appendSystemChat(isScreenShareAllowed
                        ? '🟢 Trainer granted you permission to share your screen!'
                        : '🔴 Your screen sharing permission was revoked.');
                }
                break;
            }

            case 'participants_updated': {
                if (msg.participants) participants = dedupeParticipants(msg.participants);
                renderParticipantsList();
                syncParticipantTiles();
                renderHandRaisePermissionsModal();
                break;
            }

            case 'chat_message': {
                const isSelf = msg.sender_channel === myChannel;
                appendChatBubble(msg.full_name || msg.username, msg.role, msg.message, msg.timestamp, isSelf);
                break;
            }

            case 'announcement': {
                appendAnnouncement(msg.content, msg.sender, msg.timestamp);
                if (!config.isTrainer && window.LMS && LMS.toast) {
                    LMS.toast('📢 Announcement: ' + escapeHtml(msg.content), 'info');
                }
                break;
            }

            case 'class_ended': {
                intentionallyLeft = true;
                if (isRecording) stopRecording();
                if (meshManager) meshManager.closeAll();
                alert(msg.message || 'The live session has ended.');
                window.location.href = config.dashboardUrl;
                break;
            }
        }
    }

    /* ══════════════════════════════════════
       3. LOCAL MEDIA & WEBRTC SETUP
       ══════════════════════════════════════ */
    function checkMediaSupport(featureLabel) {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            const msg =
                'Cannot access ' + featureLabel + ' over plain HTTP on a network IP (' + window.location.origin + ').\n\n' +
                'Browsers require HTTPS for microphone, camera, and screen sharing on Wi-Fi/LAN.\n' +
                'Start the server with "python run_https.py" and open https://' + window.location.host + window.location.pathname;
            alert(msg);
            return false;
        }
        return true;
    }

    async function initLocalMedia() {
        if (meshManager) return; // Already initialized

        meshManager = new WebRTCMeshManager(
            (targetChannel, signalData) => {
                sendWS({ action: 'signal', target_channel: targetChannel, data: signalData });
            },
            (peerChannel, peerMeta, remoteStream) => {
                addOrUpdateRemoteVideo(peerChannel, peerMeta, remoteStream);
                if (currentScreenSharer && currentScreenSharer.channel_name === peerChannel) {
                    updateScreenShareStage();
                }
            },
            (peerChannel) => {
                removeRemoteVideo(peerChannel);
            }
        );

        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            appendSystemChat('⚠️ Browser blocked mic/camera/screen share because this network IP is using plain HTTP. Run "python run_https.py" and open with https://');
            localStream = null;
            isMicOn = false;
            isCameraOn = false;
            meshManager.setLocalStream(null);
            renderLocalVideoTile();
            updateControlButtonsUI();
            sendWS({ action: 'media_state', is_muted: true, is_camera_on: false });
            return;
        }

        try {
            if (config.isTrainer) {
                // Trainer tries video + audio, gracefully falling back to audio-only
                try {
                    localStream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
                    isMicOn = true;
                    isCameraOn = true;
                } catch (camErr) {
                    console.warn('Camera+mic failed, trying audio-only:', camErr.message);
                    localStream = await navigator.mediaDevices.getUserMedia({ video: false, audio: true });
                    isMicOn = true;
                    isCameraOn = false;
                }
            } else {
                // Student requests audio only initially and starts muted so trainer can teach cleanly
                try {
                    localStream = await navigator.mediaDevices.getUserMedia({ video: false, audio: true });
                    localStream.getAudioTracks().forEach((t) => (t.enabled = false));
                } catch (micErr) {
                    console.warn('Student mic unavailable at join (can still listen):', micErr.message);
                    localStream = null;
                }
                isMicOn = false;
                isCameraOn = false;
            }
        } catch (err) {
            console.warn('No camera/mic available, running in listen/screen-share mode:', err.message);
            localStream = null;
            isMicOn = false;
            isCameraOn = false;
        }

        meshManager.setLocalStream(localStream);
        renderLocalVideoTile();
        updateControlButtonsUI();
        sendWS({ action: 'media_state', is_muted: !isMicOn, is_camera_on: isCameraOn });
    }

    function renderLocalVideoTile() {
        if (!localVideoContainer || !localVideo) return;
        const existingPlaceholder = localVideoContainer.querySelector('.camera-placeholder');

        const activeVideoStream = screenStream || (localStream && localStream.getVideoTracks().length && isCameraOn ? localStream : null);
        if (activeVideoStream) {
            if (existingPlaceholder) existingPlaceholder.remove();
            localVideo.style.display = 'block';
            localVideo.srcObject = activeVideoStream;
        } else {
            localVideo.style.display = 'none';
            if (!existingPlaceholder) {
                const ph = document.createElement('div');
                ph.className = 'camera-placeholder';
                ph.style.cssText = 'width:100%;height:100%;display:flex;align-items:center;justify-content:center;background:#0a0e18;';
                const initials = (config.fullName || config.username || 'U').charAt(0).toUpperCase();
                ph.innerHTML =
                    '<div style="text-align:center">' +
                    '<div style="width:60px;height:60px;border-radius:50%;background:linear-gradient(135deg,#2563eb,#8b5cf6);display:flex;align-items:center;justify-content:center;margin:0 auto;font-size:1.5rem;font-weight:600;color:#fff">' +
                    escapeHtml(initials) + '</div>' +
                    '<p style="color:#9ca3af;margin-top:.5rem;font-size:.82rem;margin-bottom:0">Camera Off</p></div>';
                localVideoContainer.insertBefore(ph, localVideoContainer.firstChild);
            }
        }
    }

    function updateControlButtonsUI() {
        if (toggleMicBtn) {
            toggleMicBtn.classList.toggle('muted', !isMicOn);
            toggleMicBtn.querySelector('i').className = isMicOn ? 'bi bi-mic-fill' : 'bi bi-mic-mute-fill';
        }
        const micInd = document.getElementById('local-mic-indicator');
        if (micInd) micInd.classList.toggle('d-none', isMicOn);

        if (toggleVideoBtn) {
            toggleVideoBtn.classList.toggle('muted', !isCameraOn);
            toggleVideoBtn.querySelector('i').className = isCameraOn ? 'bi bi-camera-video-fill' : 'bi bi-camera-video-off-fill';
        }
    }

    /* ══════════════════════════════════════
       4. MIC & CAMERA TOGGLES (Unmute to Speak!)
       ══════════════════════════════════════ */
    if (toggleMicBtn) {
        toggleMicBtn.addEventListener('click', async () => {
            if (!isAdmitted) return;

            if (!isMicOn) {
                // Ensure we actually have a live audio track when unmuting
                if (!localStream || localStream.getAudioTracks().length === 0) {
                    if (!checkMediaSupport('microphone')) return;
                    try {
                        const audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
                        const audioTrack = audioStream.getAudioTracks()[0];
                        if (!localStream) localStream = new MediaStream();
                        localStream.addTrack(audioTrack);
                        if (meshManager) {
                            meshManager.setLocalStream(localStream);
                            await meshManager.replaceAudioTrack(audioTrack);
                        }
                    } catch (err) {
                        alert('Could not access microphone: ' + err.message);
                        return;
                    }
                }
                isMicOn = true;
            } else {
                isMicOn = false;
            }

            if (meshManager) meshManager.toggleMic(isMicOn);
            updateControlButtonsUI();
            sendWS({ action: 'media_state', is_muted: !isMicOn, is_camera_on: isCameraOn });
        });
    }

    if (toggleVideoBtn) {
        toggleVideoBtn.addEventListener('click', async () => {
            if (!isAdmitted) return;

            if (!isCameraOn) {
                if (!localStream || localStream.getVideoTracks().length === 0) {
                    if (!checkMediaSupport('camera')) return;
                    try {
                        const camStream = await navigator.mediaDevices.getUserMedia({ video: true });
                        const camTrack = camStream.getVideoTracks()[0];
                        if (!localStream) localStream = new MediaStream();
                        localStream.addTrack(camTrack);
                        if (meshManager) {
                            meshManager.setLocalStream(localStream);
                            if (!isScreenSharing) {
                                await meshManager.replaceVideoTrack(camTrack);
                            }
                        }
                    } catch (err) {
                        alert('Could not access camera: ' + err.message);
                        return;
                    }
                }
                isCameraOn = true;
            } else {
                isCameraOn = false;
            }

            if (meshManager) meshManager.toggleCamera(isCameraOn);
            renderLocalVideoTile();
            updateControlButtonsUI();
            sendWS({ action: 'media_state', is_muted: !isMicOn, is_camera_on: isCameraOn });
        });
    }

    /* ══════════════════════════════════════
       5. SCREEN SHARING (Displayed on Student Interface!)
       ══════════════════════════════════════ */
    function updateStudentScreenShareButton() {
        if (!shareScreenBtn || config.isTrainer) return;
        shareScreenBtn.disabled = !isScreenShareAllowed;
        if (screenLockIcon) {
            screenLockIcon.classList.toggle('d-none', isScreenShareAllowed);
        }
    }

    if (shareScreenBtn) {
        shareScreenBtn.addEventListener('click', async () => {
            if (!isAdmitted) return;
            if (!config.isTrainer && !isScreenShareAllowed) {
                alert('Screen share requires trainer permission. Please click "Raise Hand" first.');
                return;
            }
            if (isScreenSharing) await stopScreenSharing();
            else await startScreenSharing();
        });
    }

    async function startScreenSharing() {
        if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
            checkMediaSupport('screen sharing');
            return;
        }
        try {
            screenStream = await navigator.mediaDevices.getDisplayMedia({
                video: { cursor: 'always' },
                audio: false
            });
            const screenTrack = screenStream.getVideoTracks()[0];
            isScreenSharing = true;
            shareScreenBtn.classList.add('active');

            if (meshManager) {
                await meshManager.setScreenShareTrack(screenTrack, screenStream);
            }

            currentScreenSharer = {
                channel_name: myChannel,
                username: config.username,
                full_name: config.fullName,
                role: config.isTrainer ? 'trainer' : 'student'
            };
            updateScreenShareStage();
            sendWS({ action: 'screen_share_state', active: true });

            screenTrack.onended = () => {
                if (isScreenSharing) stopScreenSharing();
            };
        } catch (err) {
            console.warn('Screen share cancelled:', err.message);
        }
    }

    async function stopScreenSharing() {
        if (screenStream) {
            screenStream.getTracks().forEach((t) => t.stop());
            screenStream = null;
        }
        isScreenSharing = false;
        if (shareScreenBtn) shareScreenBtn.classList.remove('active');

        if (meshManager) {
            await meshManager.setScreenShareTrack(null, null);
        }
        renderLocalVideoTile();

        if (currentScreenSharer && currentScreenSharer.channel_name === myChannel) {
            currentScreenSharer = null;
        }
        updateScreenShareStage();
        sendWS({ action: 'screen_share_state', active: false });
    }

    function updateScreenShareStage() {
        if (!screenShareStage || !screenShareVideo || !videoGrid) return;

        if (!currentScreenSharer) {
            screenShareStage.classList.add('d-none');
            screenShareVideo.srcObject = null;
            videoGrid.classList.remove('compact-strip');
            return;
        }

        let streamToDisplay = null;
        if (currentScreenSharer.channel_name === myChannel && screenStream) {
            streamToDisplay = screenStream;
            screenShareVideo.muted = true;
        } else if (meshManager) {
            streamToDisplay = meshManager.getRemoteStream(currentScreenSharer.channel_name);
            screenShareVideo.muted = false;
        }

        if (streamToDisplay) {
            screenShareStage.classList.remove('d-none');
            videoGrid.classList.add('compact-strip');
            screenShareVideo.srcObject = streamToDisplay;
            safePlay(screenShareVideo);
            if (screenShareLabel) {
                const name = currentScreenSharer.full_name || currentScreenSharer.username;
                screenShareLabel.textContent = (currentScreenSharer.channel_name === myChannel ? 'You are' : name + ' is') + ' presenting screen';
            }
        }
    }

    /* ══════════════════════════════════════
       6. REMOTE VIDEO TILES & AUTOPLAY AUDIO
       ══════════════════════════════════════ */
    function ensureRemoteVideoTile(peerChannel, peerMeta) {
        if (!videoGrid || !peerChannel || peerChannel === myChannel) return null;
        const peerUid = (peerMeta && peerMeta.user_id) || '';
        if (peerUid && config.userId && peerUid === config.userId) return null;

        let container = document.getElementById('video-container-' + peerChannel);
        // Prevent duplicate student profile tiles: reuse existing tile if this user_id is already mounted
        if (!container && peerUid) {
            const existingByUid = Array.from(videoGrid.querySelectorAll('.video-wrapper')).find(
                (el) => el.id !== 'local-video-container' && el.dataset.userId === peerUid
            );
            if (existingByUid) {
                const oldCh = existingByUid.dataset.channelName;
                if (oldCh && oldCh !== peerChannel && meshManager) {
                    meshManager.removePeer(oldCh);
                }
                container = existingByUid;
                container.id = 'video-container-' + peerChannel;
                container.dataset.channelName = peerChannel;
                const oldMic = container.querySelector('[id^="remote-mic-"]');
                if (oldMic) oldMic.id = 'remote-mic-' + peerChannel;
            }
        }

        const displayName = (peerMeta && (peerMeta.full_name || peerMeta.username)) || 'Participant';
        const isTrainerPeer = peerMeta && peerMeta.role === 'trainer';
        const isMuted = peerMeta ? !!peerMeta.is_muted : false;

        if (!container) {
            container = document.createElement('div');
            container.id = 'video-container-' + peerChannel;
            container.dataset.channelName = peerChannel;
            if (peerUid) container.dataset.userId = peerUid;
            container.className = 'video-wrapper' + (isTrainerPeer ? ' active-speaker' : '');

            const vid = document.createElement('video');
            vid.autoplay = true;
            vid.playsInline = true;
            vid.style.display = 'none';

            const ph = document.createElement('div');
            ph.className = 'camera-placeholder';
            ph.style.cssText = 'width:100%;height:100%;display:flex;align-items:center;justify-content:center;background:#0a0e18;';
            const initials = displayName.charAt(0).toUpperCase();
            const bgGrad = isTrainerPeer
                ? 'linear-gradient(135deg,#2563eb,#4f46e5)'
                : 'linear-gradient(135deg,#10b981,#0d9488)';
            ph.innerHTML =
                '<div style="text-align:center">' +
                '<div style="width:56px;height:56px;border-radius:50%;background:' + bgGrad + ';display:flex;align-items:center;justify-content:center;margin:0 auto;font-size:1.4rem;font-weight:600;color:#fff">' +
                escapeHtml(initials) + '</div>' +
                '<p style="color:#9ca3af;margin-top:.45rem;font-size:.8rem;margin-bottom:0">' + escapeHtml(displayName) + '</p></div>';

            const label = document.createElement('div');
            label.className = 'video-label';
            label.innerHTML =
                '<span>' + escapeHtml(displayName) + '</span> ' +
                '<span class="badge ' + (isTrainerPeer ? 'bg-primary' : 'bg-success') + ' ms-1">' +
                (isTrainerPeer ? 'Trainer' : 'Student') + '</span>' +
                '<span id="remote-mic-' + peerChannel + '" class="text-danger ms-1' + (isMuted ? '' : ' d-none') + '"><i class="bi bi-mic-mute-fill"></i></span>';

            container.appendChild(ph);
            container.appendChild(vid);
            container.appendChild(label);

            // Keep trainer tile at the front of the grid for students
            if (isTrainerPeer && videoGrid.firstChild) {
                videoGrid.insertBefore(container, videoGrid.firstChild);
            } else {
                videoGrid.appendChild(container);
            }
        }

        updateRemoteMuteBadge(peerChannel, isMuted);
        updateRemoteVideoVisibility(container, peerMeta);
        return container;
    }

    function updateRemoteVideoVisibility(container, peerMeta) {
        if (!container) return;
        const vid = container.querySelector('video');
        const ph = container.querySelector('.camera-placeholder');
        if (!vid || !ph) return;

        const stream = vid.srcObject;
        const hasLiveVideoTrack = stream && stream.getVideoTracks && stream.getVideoTracks().some((t) => t.readyState === 'live' && t.enabled);
        const cameraEnabled = peerMeta && typeof peerMeta.is_camera_on === 'boolean' ? peerMeta.is_camera_on : true;
        const isPresenting = currentScreenSharer && peerMeta && currentScreenSharer.channel_name === peerMeta.channel_name;

        if (hasLiveVideoTrack && (cameraEnabled || isPresenting)) {
            vid.style.display = 'block';
            ph.style.display = 'none';
        } else {
            vid.style.display = 'none';
            ph.style.display = 'flex';
        }
    }

    function syncParticipantTiles() {
        if (!videoGrid) return;
        const activeChannels = new Set();

        dedupeParticipants(participants).forEach((p) => {
            if (!p || !p.channel_name || p.channel_name === myChannel) return;
            if (p.user_id && config.userId && p.user_id === config.userId) return;
            activeChannels.add(p.channel_name);
            const container = ensureRemoteVideoTile(p.channel_name, p);
            if (container && meshManager) {
                const stream = meshManager.getRemoteStream(p.channel_name);
                if (stream && stream.getTracks().length > 0) {
                    const vid = container.querySelector('video');
                    if (vid && vid.srcObject !== stream) {
                        vid.srcObject = stream;
                        safePlay(vid);
                    }
                    updateRemoteVideoVisibility(container, p);
                }
            }
        });

        // Remove stale remote tiles for participants who left
        videoGrid.querySelectorAll('.video-wrapper').forEach((tile) => {
            if (tile.id === 'local-video-container') return;
            if (tile.id.startsWith('video-container-')) {
                const ch = tile.id.slice('video-container-'.length);
                if (!activeChannels.has(ch)) {
                    tile.remove();
                }
            }
        });
    }

    function addOrUpdateRemoteVideo(peerChannel, peerMeta, remoteStream) {
        const mergedMeta = participants.find((p) => p.channel_name === peerChannel) || peerMeta;
        const container = ensureRemoteVideoTile(peerChannel, mergedMeta);
        if (!container) return;

        const vid = container.querySelector('video');
        if (vid.srcObject !== remoteStream) {
            vid.srcObject = remoteStream;
        }
        updateRemoteVideoVisibility(container, mergedMeta);
        safePlay(vid);
    }

    function safePlay(videoEl) {
        const playPromise = videoEl.play();
        if (playPromise && typeof playPromise.catch === 'function') {
            playPromise.catch(() => {
                if (audioUnlockBtn) audioUnlockBtn.classList.remove('d-none');
            });
        }
    }

    if (audioUnlockBtn) {
        audioUnlockBtn.addEventListener('click', () => {
            document.querySelectorAll('video').forEach((v) => {
                if (v.id !== 'local-video') {
                    v.muted = false;
                    v.play().catch(() => {});
                }
            });
            audioUnlockBtn.classList.add('d-none');
        });
    }

    function removeRemoteVideo(peerChannel) {
        const container = document.getElementById('video-container-' + peerChannel);
        if (container) container.remove();
    }

    function updateRemoteMuteBadge(peerChannel, isMuted) {
        const ind = document.getElementById('remote-mic-' + peerChannel);
        if (ind) ind.classList.toggle('d-none', !isMuted);
    }

    /* ══════════════════════════════════════
       7. TRAINER WAITING LOBBY (Allow Students One-by-One)
       ══════════════════════════════════════ */
    function renderWaitingList() {
        if (!config.isTrainer) return;
        const count = waitingStudents.length;

        if (waitingCountBadge) waitingCountBadge.textContent = count;
        if (waitingTabBadge) {
            waitingTabBadge.textContent = count;
            waitingTabBadge.classList.toggle('d-none', count === 0);
        }
        if (waitingAlertBar) waitingAlertBar.classList.toggle('d-none', count === 0);
        if (waitingLobbySection) waitingLobbySection.classList.toggle('d-none', count === 0);

        if (waitingInlineList) {
            waitingInlineList.innerHTML = '';
            waitingStudents.forEach((st) => {
                const chip = document.createElement('div');
                chip.className = 'd-flex align-items-center gap-2 bg-dark bg-opacity-75 px-3 py-2 rounded border border-warning border-opacity-50';
                chip.innerHTML =
                    '<div><strong class="text-white small d-block">' + escapeHtml(st.full_name || st.username) + '</strong>' +
                    '<span class="text-secondary" style="font-size:.7rem">@' + escapeHtml(st.username) + ' • ' + escapeHtml(st.requested_at || '') + '</span></div>' +
                    '<button class="btn btn-sm btn-success py-0 px-2 admit-btn"><i class="bi bi-check-lg me-1"></i>Allow</button>' +
                    '<button class="btn btn-sm btn-outline-danger py-0 px-2 deny-btn"><i class="bi bi-x-lg"></i></button>';

                chip.querySelector('.admit-btn').addEventListener('click', () => admitStudent(st.channel_name));
                chip.querySelector('.deny-btn').addEventListener('click', () => denyStudent(st.channel_name));
                waitingInlineList.appendChild(chip);
            });
        }

        if (waitingLobbyList) {
            waitingLobbyList.innerHTML = '';
            waitingStudents.forEach((st) => {
                const li = document.createElement('li');
                li.className = 'list-group-item bg-transparent text-white border-secondary px-0 d-flex justify-content-between align-items-center';
                li.innerHTML =
                    '<div><span class="fw-semibold d-block">' + escapeHtml(st.full_name || st.username) + '</span>' +
                    '<span class="text-secondary small">@' + escapeHtml(st.username) + '</span></div>' +
                    '<div class="d-flex gap-1">' +
                    '<button class="btn btn-sm btn-success py-0 px-2 admit-btn">Allow</button>' +
                    '<button class="btn btn-sm btn-outline-danger py-0 px-2 deny-btn">Deny</button></div>';

                li.querySelector('.admit-btn').addEventListener('click', () => admitStudent(st.channel_name));
                li.querySelector('.deny-btn').addEventListener('click', () => denyStudent(st.channel_name));
                waitingLobbyList.appendChild(li);
            });
        }
    }

    function admitStudent(channelName) {
        sendWS({ action: 'admit_student', target_channel: channelName });
    }

    function denyStudent(channelName) {
        sendWS({ action: 'deny_student', target_channel: channelName });
    }

    if (admitAllBtn) {
        admitAllBtn.addEventListener('click', () => {
            sendWS({ action: 'admit_all' });
        });
    }

    /* ══════════════════════════════════════
       8. HAND RAISE & SCREEN PERMISSIONS
       ══════════════════════════════════════ */
    if (raiseHandBtn) {
        raiseHandBtn.addEventListener('click', () => {
            if (!isAdmitted) return;
            isHandRaised = !isHandRaised;
            raiseHandBtn.classList.toggle('active', isHandRaised);
            const badge = document.getElementById('local-hand-indicator');
            if (badge) badge.classList.toggle('d-none', !isHandRaised);
            sendWS({ action: 'hand_raise', raised: isHandRaised });
        });
    }

    if (globalScreenToggle) {
        globalScreenToggle.addEventListener('change', () => {
            sendWS({ action: 'global_screen_share', allowed: globalScreenToggle.checked });
        });
    }

    function showHandRaiseToast(channelName, displayName) {
        latestHandRaiseChannel = channelName;
        const toastEl = document.getElementById('handRaiseToast');
        const nameEl = document.getElementById('toast-username');
        if (nameEl) nameEl.textContent = displayName;
        if (toastEl && window.bootstrap) {
            new bootstrap.Toast(toastEl).show();
        }
    }

    const toastAllowBtn = document.getElementById('toast-allow-btn');
    if (toastAllowBtn) {
        toastAllowBtn.addEventListener('click', () => {
            if (latestHandRaiseChannel) {
                sendWS({ action: 'grant_screen_share', target_channel: latestHandRaiseChannel, allowed: true });
                const toastEl = document.getElementById('handRaiseToast');
                if (toastEl && window.bootstrap) {
                    const inst = bootstrap.Toast.getInstance(toastEl);
                    if (inst) inst.hide();
                }
            }
        });
    }

    function renderHandRaisePermissionsModal() {
        if (!modalPermsList || !config.isTrainer) return;
        const raisedStudents = participants.filter((p) => p.role === 'student' && p.is_hand_raised);
        if (!raisedStudents.length) {
            modalPermsList.innerHTML = '<div class="text-secondary small text-center py-2">No student hand-raise requests right now.</div>';
            return;
        }
        modalPermsList.innerHTML = '';
        raisedStudents.forEach((st) => {
            const row = document.createElement('div');
            row.className = 'list-group-item bg-dark text-white border-secondary d-flex justify-content-between align-items-center';
            row.innerHTML =
                '<span>' + escapeHtml(st.full_name || st.username) + ' ✋</span>' +
                '<button class="btn btn-sm btn-primary py-0 px-2">Allow Screen Share</button>';
            row.querySelector('button').addEventListener('click', () => {
                sendWS({ action: 'grant_screen_share', target_channel: st.channel_name, allowed: true });
            });
            modalPermsList.appendChild(row);
        });
    }

    /* ══════════════════════════════════════
       9. LOCAL RECORDING (Trainer)
       ══════════════════════════════════════ */
    if (recordBtn) {
        recordBtn.addEventListener('click', () => {
            if (!isRecording) startRecording();
            else stopRecording();
        });
    }

    function startRecording() {
        const stream = screenStream || localStream;
        if (!stream) {
            alert('No active media or screen stream available to record.');
            return;
        }
        recordedChunks = [];
        try {
            mediaRecorder = new MediaRecorder(stream, { mimeType: 'video/webm;codecs=vp9,opus' });
        } catch (_) {
            mediaRecorder = new MediaRecorder(stream);
        }
        mediaRecorder.ondataavailable = (e) => {
            if (e.data && e.data.size > 0) recordedChunks.push(e.data);
        };
        mediaRecorder.onstop = () => {
            const blob = new Blob(recordedChunks, { type: 'video/webm' });
            const a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = 'lecture_' + (config.meetingKey || 'recording') + '.webm';
            a.click();
            setTimeout(() => URL.revokeObjectURL(a.href), 100);
        };
        mediaRecorder.start(1000);
        isRecording = true;
        recordBtn.classList.add('muted');
        if (recordingBadge) recordingBadge.style.display = 'flex';
        appendSystemChat('🔴 Local recording started.');
    }

    function stopRecording() {
        if (mediaRecorder && mediaRecorder.state !== 'inactive') mediaRecorder.stop();
        isRecording = false;
        if (recordBtn) recordBtn.classList.remove('muted');
        if (recordingBadge) recordingBadge.style.display = 'none';
        appendSystemChat('⬛ Recording stopped & saved.');
    }

    /* ══════════════════════════════════════
       10. LEAVE / CANCEL / BROWSER BACK / END CLASS
       ══════════════════════════════════════ */
    if (waitingCancelBtn) {
        waitingCancelBtn.addEventListener('click', (e) => {
            e.preventDefault();
            exitRoomGracefully('cancel_join');
            window.location.href = waitingCancelBtn.getAttribute('href') || config.dashboardUrl;
        });
    }

    if (leaveClassBtn) {
        leaveClassBtn.addEventListener('click', () => {
            if (confirm('Are you sure you want to leave the meeting room?')) {
                exitRoomGracefully('leave_room');
                window.location.href = config.dashboardUrl;
            }
        });
    }

    // Handle browser Back button, tab close, or page navigation immediately
    window.addEventListener('pagehide', () => {
        exitRoomGracefully();
    });
    window.addEventListener('beforeunload', () => {
        exitRoomGracefully();
    });
    window.addEventListener('pageshow', (e) => {
        if (e.persisted) {
            window.location.reload();
        }
    });

    if (endClassBtn) {
        endClassBtn.addEventListener('click', () => {
            if (confirm('End this live session for ALL students and record final attendance?')) {
                intentionallyLeft = true;
                if (isRecording) stopRecording();
                sendWS({ action: 'end_class' });
            }
        });
    }

    /* ══════════════════════════════════════
       11. SIDE PANEL TABS, CHAT, ANNOUNCEMENTS & PARTICIPANTS
       ══════════════════════════════════════ */
    document.querySelectorAll('.side-panel-tab').forEach((tab) => {
        tab.addEventListener('click', () => {
            document.querySelectorAll('.side-panel-tab').forEach((t) => t.classList.remove('active'));
            tab.classList.add('active');
            document.querySelectorAll('.tab-pane').forEach((p) => p.classList.add('d-none'));
            const target = tab.getAttribute('data-target');
            if (target) document.getElementById(target).classList.remove('d-none');
        });
    });

    function sendChatMessage() {
        if (!isAdmitted || !chatInput) return;
        const text = chatInput.value.trim();
        if (!text) return;
        sendWS({ action: 'chat', message: text });
        chatInput.value = '';
    }

    if (sendChatBtn && chatInput) {
        sendChatBtn.addEventListener('click', sendChatMessage);
        chatInput.addEventListener('keypress', (e) => { if (e.key === 'Enter') sendChatMessage(); });
    }

    function renderChatHistory(history) {
        if (!chatMessageList) return;
        chatMessageList.innerHTML = '';
        history.forEach((item) => {
            appendChatBubble(item.full_name || item.username, item.role, item.message, item.timestamp, item.sender_channel === myChannel);
        });
    }

    function appendChatBubble(displayName, role, message, timeStr, isSelf) {
        if (!chatMessageList) return;
        const div = document.createElement('div');
        div.className = 'chat-bubble' + (isSelf ? ' self' : '');
        div.innerHTML =
            '<div class="meta">' + escapeHtml(displayName) + ' (' + escapeHtml(role) + ') • ' + escapeHtml(timeStr || '') + '</div>' +
            '<div class="text">' + escapeHtml(message) + '</div>';
        chatMessageList.appendChild(div);
        chatMessageList.scrollTop = chatMessageList.scrollHeight;
    }

    function appendSystemChat(msg) {
        if (!chatMessageList) return;
        const div = document.createElement('div');
        div.className = 'text-center my-2';
        div.innerHTML = '<span class="badge bg-secondary bg-opacity-50 px-3 py-2 text-wrap" style="font-size:.76rem">' + msg + '</span>';
        chatMessageList.appendChild(div);
        chatMessageList.scrollTop = chatMessageList.scrollHeight;
    }

    if (sendAnnouncementBtn && announcementInput) {
        sendAnnouncementBtn.addEventListener('click', () => {
            const text = announcementInput.value.trim();
            if (!text) return;
            sendWS({ action: 'announcement', content: text });
            announcementInput.value = '';
        });
    }

    function renderAnnouncementsHistory(list) {
        if (!announcementList) return;
        announcementList.innerHTML = '';
        list.forEach((item) => appendAnnouncement(item.content, item.sender, item.timestamp));
    }

    function appendAnnouncement(content, sender, timeStr) {
        if (!announcementList) return;
        const div = document.createElement('div');
        div.className = 'glass-card p-3 border-warning mb-2 bg-warning bg-opacity-10';
        div.innerHTML =
            '<span class="small text-warning d-block mb-1">📢 ' + escapeHtml(sender || 'Trainer') + ' • ' + escapeHtml(timeStr || '') + '</span>' +
            '<p class="small mb-0 text-white">' + escapeHtml(content) + '</p>';
        announcementList.appendChild(div);
    }

    function renderParticipantsList() {
        if (!participantList) return;
        participantList.innerHTML = '';
        participants.forEach((p) => {
            const isSelf = p.channel_name === myChannel;
            const li = document.createElement('li');
            li.className = 'list-group-item bg-transparent text-white border-secondary px-0 d-flex justify-content-between align-items-center';
            const roleBadge = p.role === 'trainer' ? '<span class="badge bg-primary mt-1">Trainer</span>' : '<span class="badge bg-success mt-1">Student</span>';
            const micIcon = p.is_muted ? '<i class="bi bi-mic-mute-fill text-danger ms-2" title="Muted"></i>' : '<i class="bi bi-mic-fill text-success ms-2" title="Unmuted"></i>';
            const handBadge = p.is_hand_raised ? '<span class="badge hand-raised-badge ms-1">✋</span>' : '';

            li.innerHTML =
                '<div><span class="fw-semibold">' + escapeHtml(p.full_name || p.username) + (isSelf ? ' (You)' : '') + '</span><div>' + roleBadge + '</div></div>' +
                '<div>' + handBadge + micIcon + '</div>';
            participantList.appendChild(li);
        });
        if (participantCount) participantCount.textContent = participants.length || 1;
    }

    /* ══════════════════════════════════════
       12. SESSION TIMER & AUTO-END AT SCHEDULED END TIME
       ══════════════════════════════════════ */
    if (timerEl) {
        const startTime = config.startedAt ? new Date(config.startedAt) : new Date();
        const endTimeMs = config.endsAt ? new Date(config.endsAt).getTime() : null;
        let autoEndTriggered = false;

        setInterval(() => {
            const nowMs = Date.now();
            const diff = Math.max(0, Math.floor((nowMs - startTime.getTime()) / 1000));
            const hh = String(Math.floor(diff / 3600)).padStart(2, '0');
            const mm = String(Math.floor((diff % 3600) / 60)).padStart(2, '0');
            const ss = String(diff % 60).padStart(2, '0');
            timerEl.textContent = hh + ':' + mm + ':' + ss;

            if (config.isTrainer && endTimeMs && !autoEndTriggered && nowMs >= endTimeMs) {
                autoEndTriggered = true;
                intentionallyLeft = true;
                if (isRecording) stopRecording();
                sendWS({ action: 'end_class' });
            }
        }, 1000);
    }

    /* ── Helpers ───────────────────────────── */
    function escapeHtml(t) {
        return String(t || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    /* ── Boot ──────────────────────────────── */
    connectWebSocket();
});
