// Load after uhttpd forks so this request owns its LuCI/ubus connection.
import dispatch from 'luci.dispatcher';
import request from 'luci.http';

global.one_kvm_luci_request = function(env) {
	// Use uhttpd's native TLS state; caller-supplied protocol headers are ignored.

	let req = request(env, uhttpd.recv, uhttpd.send);
	dispatch(req);
	req.close();
};
