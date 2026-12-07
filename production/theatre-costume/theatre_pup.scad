// THEATRE PUP - editable dimensional reference, millimetres.
// Export each part separately. These are prototypes pending actual-robot fitting.
part = "hat"; // hat, cap, bow, badge, coupon
$fn = 192;
brim_w = 86;
brim_d = 68;
crown_w = 53;
crown_d = 44;
wall = 1.4;
crown_h = 30.4;
brim_t = 1.6;
fit_clearance_per_side = 0.2;
inner_w = crown_w - 2*wall;
inner_d = crown_d - 2*wall;

module oval(w,d) { scale([w/2,d/2]) circle(r=1); }
module slot(w,h,r=.7) { offset(r=r) square([w-2*r,h-2*r],center=true); }
module ring(ow,od,iw,id) { difference() { oval(ow,od); oval(iw,id); } }

module hat() {
    union() {
        linear_extrude(brim_t) difference() {
            ring(brim_w,brim_d,inner_w,inner_d);
            for(x=[-33.5,33.5]) translate([x,0]) slot(3,13);
        }
        translate([0,0,1.2]) linear_extrude(crown_h)
            ring(crown_w,crown_d,inner_w,inner_d);
    }
}
module cap() {
    plug_w=inner_w-2*fit_clearance_per_side;
    plug_d=inner_d-2*fit_clearance_per_side;
    union() {
        linear_extrude(1.4) oval(crown_w+1,crown_d+1);
        translate([0,0,1.2]) linear_extrude(2.2)
            ring(plug_w,plug_d,plug_w-2.4,plug_d-2.4);
    }
}
module bow() {
    union() {
        linear_extrude(3) difference() {
            polygon([[-34,-15],[-10,-7],[0,-8],[10,-7],[34,-15],[31,0],
                     [34,15],[10,7],[0,8],[-10,7],[-34,15],[-31,0]]);
            for(x=[-18,18]) translate([x,0]) slot(3,13);
        }
        translate([0,0,2.7]) linear_extrude(1.9) slot(22,16,2);
    }
}
module star2d() {
    polygon([for(i=[0:9]) let(r=i%2==0?17:8,a=90+i*36) [r*cos(a),r*sin(a)]]);
}
module badge() {
    union() {
        linear_extrude(2) difference() {
            circle(r=21);
            for(x=[-17.5,17.5]) translate([x,0]) circle(r=1.3);
        }
        translate([0,0,1.8]) linear_extrude(1.4) star2d();
    }
}
if(part=="hat") hat();
else if(part=="cap") cap();
else if(part=="bow") bow();
else if(part=="badge") badge();
else if(part=="coupon") linear_extrude(2) ring(crown_w,crown_d,inner_w,inner_d);
