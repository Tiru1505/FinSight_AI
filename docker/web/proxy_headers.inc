proxy_set_header Host $http_host;  # keeps the port, so the same-origin check matches
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $remote_addr;  # one trusted hop: the real client address
proxy_set_header X-Forwarded-Proto $fwd_proto;
proxy_set_header X-Request-ID $request_id;
