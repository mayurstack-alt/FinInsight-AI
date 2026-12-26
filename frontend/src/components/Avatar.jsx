import { useState } from 'react'
import { validAvatar } from '../lib/profile'
export default function Avatar({ user, preview = false }) {
  const [failed, setFailed] = useState()
  const src = user.avatar_url
  const name = user.full_name || user.email || 'Account'
  return (
    <>
      <span className="avatar" aria-hidden="true">
        {src && validAvatar(src) && failed !== src ? (
          <img
            src={src}
            alt=""
            referrerPolicy="no-referrer"
            onError={() => setFailed(src)}
          />
        ) : (
          name[0].toUpperCase()
        )}
      </span>
      {preview && src && failed === src && (
        <small role="status">Preview unavailable. Check the image link.</small>
      )}
    </>
  )
}
