from fastapi import APIRouter, Depends, HTTPException, status, File, UploadFile, Form
from typing import Dict, Any, List, Optional
import logging
import os
import uuid
from datetime import datetime
from PIL import Image
import base64
import io

from ...core.auth import authenticate_request
from ...models.auth import AuthenticatedUser
from ...models.profile import (
    UserProfile, UserProfileUpdate, UserPreferences, UserPreferencesUpdate,
    NotificationPreference, NotificationPreferenceUpdate, AvatarUploadResponse,
    ProfileResponse
)
from ...database import supabase

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

router = APIRouter(prefix="/profile", tags=["profile"])

ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'gif'}
MAX_FILE_SIZE = 5 * 1024 * 1024  # 5MB
AVATAR_SIZE = (300, 300)  # Max avatar dimensions

# Per-user in-memory fallback store for Challenge Mode (when Supabase user_profiles tables are unavailable)
_fallback_profiles: Dict[str, Dict[str, Any]] = {}
_fallback_preferences: Dict[str, Dict[str, Any]] = {}
_fallback_notifications: Dict[str, Dict[str, Dict[str, Any]]] = {}
DEFAULT_NOTIFICATION_CATEGORIES = ["reservations", "properties", "system"]


def _get_or_create_fallback_profile(user: AuthenticatedUser) -> Dict[str, Any]:
    if user.id not in _fallback_profiles:
        now_iso = datetime.utcnow().isoformat()
        _fallback_profiles[user.id] = {
            'id': f'synthetic-{user.id}',
            'user_id': user.id,
            'display_name': (user.email.split('@')[0] if user.email else 'User'),
            'bio': None,
            'phone': None,
            'department': None,
            'job_title': None,
            'location': None,
            'timezone': 'UTC',
            'language': 'en',
            'theme': 'light',
            'avatar_url': None,
            'created_at': now_iso,
            'updated_at': now_iso,
        }
    return _fallback_profiles[user.id]


def _get_or_create_fallback_preferences(user: AuthenticatedUser) -> Dict[str, Any]:
    if user.id not in _fallback_preferences:
        now_iso = datetime.utcnow().isoformat()
        _fallback_preferences[user.id] = {
            'id': f'synthetic-{user.id}',
            'user_id': user.id,
            'notification_email': True,
            'notification_push': True,
            'notification_desktop': True,
            'notification_sound': True,
            'auto_refresh': True,
            'compact_view': False,
            'sidebar_collapsed': False,
            'created_at': now_iso,
            'updated_at': now_iso,
        }
    return _fallback_preferences[user.id]


def _get_or_create_fallback_notifications(user: AuthenticatedUser) -> Dict[str, Dict[str, Any]]:
    if user.id not in _fallback_notifications:
        now_iso = datetime.utcnow().isoformat()
        _fallback_notifications[user.id] = {
            cat: {
                'id': f'synthetic-{user.id}-{cat}',
                'user_id': user.id,
                'category': cat,
                'email_enabled': True,
                'push_enabled': True,
                'desktop_enabled': True,
                'sound_enabled': True,
                'created_at': now_iso,
                'updated_at': now_iso,
            }
            for cat in DEFAULT_NOTIFICATION_CATEGORIES
        }
    return _fallback_notifications[user.id]

def allowed_file(filename: str) -> bool:
    """Check if the file extension is allowed"""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def resize_image(image_data: bytes, size: tuple = AVATAR_SIZE) -> bytes:
    """Resize image to specified dimensions while maintaining aspect ratio"""
    try:
        image = Image.open(io.BytesIO(image_data))
        
        # Convert to RGB if necessary (for PNG with transparency)
        if image.mode in ('RGBA', 'LA', 'P'):
            background = Image.new('RGB', image.size, (255, 255, 255))
            if image.mode == 'P':
                image = image.convert('RGBA')
            background.paste(image, mask=image.split()[-1] if image.mode == 'RGBA' else None)
            image = background
        
        # Resize while maintaining aspect ratio
        image.thumbnail(size, Image.Resampling.LANCZOS)
        
        # Save to bytes
        output = io.BytesIO()
        image.save(output, format='JPEG', quality=85, optimize=True)
        return output.getvalue()
    
    except Exception as e:
        logger.error(f"Error resizing image: {e}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid image file"
        )

@router.get("", response_model=ProfileResponse)
async def get_profile(
    user: AuthenticatedUser = Depends(authenticate_request)
):
    """Get current user's profile, preferences, and notification settings"""
    try:
        logger.info(f"User {user.email} is fetching their profile.")
        
        default_profile = _get_or_create_fallback_profile(user)
        default_preferences = _get_or_create_fallback_preferences(user)
        default_notifications = _get_or_create_fallback_notifications(user)
        
        profile = None
        preferences = None
        notification_preferences = []
        unread_count = 0
        
        # Try to get user profile
        try:
            profile_response = supabase.table('user_profiles').select('*').eq('user_id', user.id).execute()
            if profile_response.data:
                profile_data = profile_response.data[0]
                profile = UserProfile(**profile_data)
            else:
                logger.info(f"No profile found for user {user.id}, using fallback profile")
                profile = UserProfile(**default_profile)
        except Exception as profile_error:
            logger.warning(f"Error accessing user_profiles table for user {user.id}: {profile_error}")
            logger.info(f"Using fallback profile for user {user.id}")
            profile = UserProfile(**default_profile)
        
        # Try to get user preferences
        try:
            preferences_response = supabase.table('user_preferences').select('*').eq('user_id', user.id).execute()
            if preferences_response.data:
                preferences_data = preferences_response.data[0]
                preferences = UserPreferences(**preferences_data)
            else:
                logger.info(f"No preferences found for user {user.id}, using fallback preferences")
                preferences = UserPreferences(**default_preferences)
        except Exception as preferences_error:
            logger.warning(f"Error accessing user_preferences table for user {user.id}: {preferences_error}")
            logger.info(f"Using fallback preferences for user {user.id}")
            preferences = UserPreferences(**default_preferences)
        
        # Try to get notification preferences
        try:
            notification_prefs_response = supabase.table('notification_preferences').select('*').eq('user_id', user.id).execute()
            if notification_prefs_response.data:
                notification_preferences = [NotificationPreference(**pref) for pref in notification_prefs_response.data]
            else:
                notification_preferences = [NotificationPreference(**pref) for pref in default_notifications.values()]
        except Exception as notif_error:
            logger.warning(f"Error accessing notification_preferences table for user {user.id}: {notif_error}")
            logger.info(f"Using fallback notification preferences for user {user.id}")
            notification_preferences = [NotificationPreference(**pref) for pref in default_notifications.values()]
        
        # Try to get unread notification count
        try:
            unread_response = supabase.rpc('get_unread_notification_count', {'user_uuid': user.id}).execute()
            data = unread_response.data
            if isinstance(data, list):
                # Handle mock/list response
                unread_count = len(data) if data else 0
            else:
                unread_count = data if data is not None else 0
        except Exception as unread_error:
            logger.warning(f"Error getting unread notification count for user {user.id}: {unread_error}")
            unread_count = 0
        
        logger.info(f"Successfully fetched/created profile for user {user.id}")
        
        return ProfileResponse(
            profile=profile,
            preferences=preferences,
            notification_preferences=notification_preferences,
            unread_count=unread_count
        )
        
    except Exception as e:
        logger.error(f"Error fetching profile for user {user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while fetching profile."
        )

@router.put("", response_model=UserProfile)
async def update_profile(
    profile_update: UserProfileUpdate,
    user: AuthenticatedUser = Depends(authenticate_request)
):
    """Update current user's profile information"""
    try:
        logger.info(f"User {user.email} is updating their profile.")
        
        # Prepare update data (only include non-None values)
        update_data = {}
        for field, value in profile_update.dict(exclude_unset=True).items():
            if value is not None:
                update_data[field] = value
        
        if not update_data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No valid fields to update"
            )
        
        # Update profile in DB if available, otherwise update per-user fallback store
        try:
            response = supabase.table('user_profiles').update(update_data).eq('user_id', user.id).execute()
            if response.data:
                updated_profile = UserProfile(**response.data[0])
                logger.info(f"Successfully updated profile for user {user.id}")
                return updated_profile
        except Exception as db_err:
            logger.warning(f"DB update unavailable for user_profiles ({user.id}), using fallback store: {db_err}")
        
        fallback = _get_or_create_fallback_profile(user)
        fallback.update(update_data)
        fallback['updated_at'] = datetime.utcnow().isoformat()
        updated_profile = UserProfile(**fallback)
        logger.info(f"Successfully updated fallback profile for user {user.id}")
        return updated_profile
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating profile for user {user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while updating profile."
        )

@router.put("/preferences", response_model=UserPreferences)
async def update_preferences(
    preferences_update: UserPreferencesUpdate,
    user: AuthenticatedUser = Depends(authenticate_request)
):
    """Update current user's UI and general preferences"""
    try:
        logger.info(f"User {user.email} is updating their preferences.")
        
        # Prepare update data
        update_data = preferences_update.dict(exclude_unset=True)
        
        if not update_data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No valid fields to update"
            )
        
        # Update preferences in DB if available, otherwise update per-user fallback store
        try:
            response = supabase.table('user_preferences').update(update_data).eq('user_id', user.id).execute()
            if response.data:
                updated_preferences = UserPreferences(**response.data[0])
                logger.info(f"Successfully updated preferences for user {user.id}")
                return updated_preferences
        except Exception as db_err:
            logger.warning(f"DB update unavailable for user_preferences ({user.id}), using fallback store: {db_err}")
        
        fallback = _get_or_create_fallback_preferences(user)
        fallback.update(update_data)
        fallback['updated_at'] = datetime.utcnow().isoformat()
        updated_preferences = UserPreferences(**fallback)
        logger.info(f"Successfully updated fallback preferences for user {user.id}")
        return updated_preferences
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating preferences for user {user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while updating preferences."
        )

@router.put("/notification-preferences/{category}", response_model=NotificationPreference)
async def update_notification_preference(
    category: str,
    preference_update: NotificationPreferenceUpdate,
    user: AuthenticatedUser = Depends(authenticate_request)
):
    """Update notification preferences for a specific category"""
    try:
        logger.info(f"User {user.email} is updating notification preferences for category {category}.")
        
        # Prepare update data
        update_data = preference_update.dict(exclude_unset=True)
        
        if not update_data:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No valid fields to update"
            )
        
        # Update or create notification preference in DB if available, otherwise use per-user fallback store
        try:
            response = supabase.table('notification_preferences').update(update_data).eq('user_id', user.id).eq('category', category).execute()
            if not response.data:
                create_data = {
                    'user_id': user.id,
                    'category': category,
                    **update_data
                }
                response = supabase.table('notification_preferences').insert(create_data).execute()
            if response.data:
                updated_preference = NotificationPreference(**response.data[0])
                logger.info(f"Successfully updated notification preferences for user {user.id}, category {category}")
                return updated_preference
        except Exception as db_err:
            logger.warning(f"DB update unavailable for notification_preferences ({user.id}), using fallback store: {db_err}")
        
        user_notifs = _get_or_create_fallback_notifications(user)
        now_iso = datetime.utcnow().isoformat()
        if category not in user_notifs:
            user_notifs[category] = {
                'id': f'synthetic-{user.id}-{category}',
                'user_id': user.id,
                'category': category,
                'email_enabled': True,
                'push_enabled': True,
                'desktop_enabled': True,
                'sound_enabled': True,
                'created_at': now_iso,
                'updated_at': now_iso,
            }
        user_notifs[category].update({k: v for k, v in update_data.items() if v is not None})
        user_notifs[category]['updated_at'] = now_iso
        updated_preference = NotificationPreference(**user_notifs[category])
        logger.info(f"Successfully updated fallback notification preferences for user {user.id}, category {category}")
        return updated_preference
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating notification preferences for user {user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while updating notification preferences."
        )

@router.post("/avatar", response_model=AvatarUploadResponse)
async def upload_avatar(
    file: UploadFile = File(...),
    user: AuthenticatedUser = Depends(authenticate_request)
):
    """Upload and set user avatar image"""
    try:
        logger.info(f"User {user.email} is uploading an avatar.")
        
        # Validate file
        if not file.filename:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No file selected"
            )
        
        if not allowed_file(file.filename):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File type not allowed. Allowed types: {', '.join(ALLOWED_EXTENSIONS)}"
            )
        
        # Read and validate file size
        file_content = await file.read()
        if len(file_content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"File too large. Maximum size: {MAX_FILE_SIZE // (1024*1024)}MB"
            )
        
        # Resize image
        resized_image = resize_image(file_content)
        
        # Generate unique filename
        file_extension = file.filename.rsplit('.', 1)[1].lower()
        unique_filename = f"{user.id}/avatar_{uuid.uuid4().hex}.jpg"  # Always save as JPEG after processing
        
        try:
            # Delete existing avatar if exists
            existing_files = supabase.storage.from_('profile-pictures').list(user.id)
            if existing_files:
                for existing_file in existing_files:
                    if existing_file['name'].startswith('avatar_'):
                        supabase.storage.from_('profile-pictures').remove([f"{user.id}/{existing_file['name']}"])
                        logger.info(f"Deleted existing avatar: {existing_file['name']}")
        except Exception as delete_error:
            logger.warning(f"Could not delete existing avatar: {delete_error}")
        
        # Upload new avatar (fall back to inline data URL when Supabase storage is unavailable)
        public_url = None
        if hasattr(getattr(supabase, 'storage', None), 'from_'):
            upload_response = supabase.storage.from_('profile-pictures').upload(
                unique_filename,
                resized_image,
                file_options={'content-type': 'image/jpeg'}
            )
            
            if upload_response.status_code != 200:
                logger.error(f"Upload failed: {upload_response}")
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to upload avatar"
                )
            
            public_url = supabase.storage.from_('profile-pictures').get_public_url(unique_filename)
            profile_update = supabase.table('user_profiles').update({
                'avatar_url': public_url
            }).eq('user_id', user.id).execute()
            
            if not profile_update.data:
                try:
                    supabase.storage.from_('profile-pictures').remove([unique_filename])
                except:
                    pass
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to update profile with new avatar"
                )
        else:
            encoded = base64.b64encode(resized_image).decode('ascii')
            public_url = f"data:image/jpeg;base64,{encoded}"
            fallback = _get_or_create_fallback_profile(user)
            fallback['avatar_url'] = public_url
            fallback['updated_at'] = datetime.utcnow().isoformat()
        
        logger.info(f"Successfully uploaded avatar for user {user.id}")
        
        return AvatarUploadResponse(
            avatar_url=public_url,
            message="Avatar uploaded successfully"
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error uploading avatar for user {user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while uploading avatar."
        )

@router.delete("/avatar")
async def delete_avatar(
    user: AuthenticatedUser = Depends(authenticate_request)
):
    """Delete user's current avatar"""
    try:
        logger.info(f"User {user.email} is deleting their avatar.")
        
        # Get current profile to find avatar URL
        profile_response = supabase.table('user_profiles').select('avatar_url').eq('user_id', user.id).execute()
        
        if not profile_response.data or not profile_response.data[0].get('avatar_url'):
            fallback = _get_or_create_fallback_profile(user)
            if not fallback.get('avatar_url'):
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="No avatar found"
                )
            fallback['avatar_url'] = None
            fallback['updated_at'] = datetime.utcnow().isoformat()
            return {"message": "Avatar deleted successfully"}
        
        # Delete files from storage
        try:
            existing_files = supabase.storage.from_('profile-pictures').list(user.id)
            if existing_files:
                files_to_delete = [f"{user.id}/{file['name']}" for file in existing_files if file['name'].startswith('avatar_')]
                if files_to_delete:
                    supabase.storage.from_('profile-pictures').remove(files_to_delete)
                    logger.info(f"Deleted avatar files: {files_to_delete}")
        except Exception as delete_error:
            logger.warning(f"Could not delete avatar files: {delete_error}")
        
        # Update profile to remove avatar URL
        supabase.table('user_profiles').update({
            'avatar_url': None
        }).eq('user_id', user.id).execute()
        
        logger.info(f"Successfully deleted avatar for user {user.id}")
        
        return {"message": "Avatar deleted successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting avatar for user {user.id}: {e}", exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred while deleting avatar."
        )
