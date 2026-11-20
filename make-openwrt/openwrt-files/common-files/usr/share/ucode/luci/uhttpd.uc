{%

global.handle_request = function(env) {
	// uhttpd compiles this template in its parent, then forks for each request.
	// Import LuCI only in the child: dispatcher opens ubus at module scope.
	// A pre-fork ubus connection is shared by children and races their replies.
	loadfile('/usr/share/one-kvm/luci-request.uc', { raw_mode: true })();
	global.one_kvm_luci_request(env);
};
